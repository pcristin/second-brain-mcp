"""Run the Compose viewer and Caddy in an isolated, loopback-only test project."""
import hashlib
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from wiki_viewer import snapshot

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.view_wiki import demo
from scripts.viewer_demo import populate


def check_isolation(config, project):
    services = config["services"]
    ports = [(name, p.get("host_ip"), p.get("published"), p["target"], p["protocol"])
             for name, service in services.items() for p in service.get("ports", [])]
    if (config["name"] != project or set(services) != {"viewer", "proxy"}
            or ports != [("proxy", "127.0.0.1", None, 443, "tcp")]
            or set(config["networks"]) != {"default"} or services["viewer"].get("network_mode") != "none"):
        raise RuntimeError("Expected only the temporary loopback HTTPS endpoint")
    for service in services.values():
        if service.get("container_name") or service.get("network_mode", "none") != "none":
            raise RuntimeError("Expected isolated containers")
    for kind in ("networks", "volumes"):
        for item in config.get(kind, {}).values():
            if item.get("external") or not item["name"].startswith(project + "_"):
                raise RuntimeError("Expected only project-owned networks and volumes")


def wait_for_gate(port):
    # Only this disposable Caddy instance uses a self-signed local CA.
    context = ssl._create_unverified_context()
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        conn = HTTPSConnection("localhost", port, context=context, timeout=2)
        try:
            conn.request("GET", "/viewer/")
            response = conn.getresponse()
            if response.status == 200 and b"Viewer key" in response.read():
                return
        except (OSError, HTTPException):
            pass
        finally:
            conn.close()
        time.sleep(0.25)
    raise RuntimeError("The test proxy did not serve the HTTPS sign-in page")


def main():
    browser = (os.environ.get("CHROME_PATH") or shutil.which("google-chrome")
               or shutil.which("chromium") or shutil.which("chromium-browser"))
    if not browser or not os.access(browser, os.X_OK):
        raise SystemExit("Install Chrome or Chromium, or set CHROME_PATH to its executable.")
    project = "viewer-test-" + secrets.token_hex(8)
    with TemporaryDirectory() as directory:
        root = Path(directory)
        sample = root / "sample"
        path, _ = demo(sample)
        override = root / "override.yaml"
        env = dict(os.environ, VIEWER_HOST="localhost", COMPOSE_DISABLE_ENV_FILE="1")
        command = ["docker", "--context", "default", "compose", "-p", project,
                   "-f", ROOT / "deploy/viewer/compose.yaml", "-f", override]

        def compose(*args, timeout=60):
            return subprocess.run([*command, *args], cwd=root, env=env, check=True,
                                  stdout=subprocess.PIPE, text=True, timeout=timeout).stdout

        # Docker allocates and holds the loopback port. Only the viewer needs
        # to be reconfigured once we know the browser's exact HTTPS origin.
        proxy_config = """
services:
  proxy:
    ports: !override ["127.0.0.1::443"]
"""
        override.write_text(proxy_config)
        check_isolation(json.loads(compose("config", "--format", "json")), project)
        try:
            compose("up", "--detach", "--wait", timeout=300)
            endpoint = compose("port", "proxy", "443").strip()
            match = re.fullmatch(r"127\.0\.0\.1:([0-9]+)", endpoint)
            if not match or not 0 < int(match[1]) <= 65535:
                raise RuntimeError("Expected a single allocated loopback HTTPS port")
            port = int(match[1])
            origin = f"https://localhost:{port}"

            def start_viewer(selection=""):
                override.write_text(proxy_config + f"""
  viewer:
    environment:
      VIEWER_ORIGIN: "{origin}"
""" + selection)
                check_isolation(json.loads(compose("config", "--format", "json")), project)
                compose("up", "--detach", "--wait", "--no-deps", "viewer")
                wait_for_gate(port)

            def read_key():
                return compose("exec", "-T", "--user", "10001:10001", "viewer", "cat", "/state/viewer.key").strip()

            start_viewer()
            key = read_key()
            if not re.fullmatch("[0-9a-f]{64}", key):
                raise RuntimeError("Expected a generated viewer key")
            compose("restart", "viewer")
            wait_for_gate(port)
            assert key == read_key()
            compose("exec", "-T", "viewer", "python", "/app/start.py", "rotate-key")
            # Follow the documented switch from the demo to a pinned wiki.
            # A distinct, synthetic digest proves which copy was actually read.
            page = sample / path
            with page.open("ab") as note:
                note.write(b"\nHosted from the read-only mount.\n")
            for entry in (sample / "wiki", page.parent):
                entry.chmod(0o755)
            page.chmod(0o644)
            digest = hashlib.sha256(page.read_bytes()).hexdigest()
            before = snapshot(sample)
            start_viewer(f"""
    command: ["--vault", "/vault", "--open", "{path}", "--sha256", "{digest}"]
    volumes:
      - type: bind
        source: "{sample / 'wiki'}"
        target: /vault/wiki
        read_only: true
        bind:
          create_host_path: false
""")
            # Check the effective mount in the running container, even when the
            # test user would also lack write access from Unix permissions.
            compose("exec", "-T", "--user", "10001:10001", "viewer", "python", "-I", "-c",
                    "import os; assert os.statvfs('/vault/wiki').f_flag & os.ST_RDONLY")
            replacement = read_key()
            assert replacement != key
            data = dict(url=origin + "/viewer/", key=replacement, previous=key, digest=digest)
            subprocess.run(["node", Path(__file__).with_name("hosted_viewer.cjs")],
                           input=json.dumps(data), env=dict(os.environ, CHROME_PATH=browser),
                           check=True, text=True, timeout=60)
            start_viewer('    command: ["--demo", "--browse"]\n')
            # Build the expected source bytes outside the mounted vault.
            expected = root / "expected"
            demo(expected)
            populate(expected)
            clips = expected / "wiki/decisions/2026-06-01-moonflower-clips.md"
            data = dict(url=origin + "/viewer/", key=replacement, browse=True,
                        source_digest=hashlib.sha256(clips.read_bytes()).hexdigest())
            subprocess.run(["node", Path(__file__).with_name("hosted_viewer.cjs")],
                           input=json.dumps(data), env=dict(os.environ, CHROME_PATH=browser),
                           check=True, text=True, timeout=60)
            logs = compose("logs", "--no-color")
            assert key not in logs and replacement not in logs
            assert snapshot(sample) == before
        finally:
            compose("down", "--volumes", "--timeout", "5")
    print("Verified sign-in, read-only access and logout through Compose and Caddy.")


if __name__ == "__main__":
    main()
