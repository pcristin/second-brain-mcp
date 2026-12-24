"""Run the Compose viewer and Caddy in an isolated, loopback-only test project."""
import hashlib
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from wiki_viewer import snapshot

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.view_wiki import demo


def check_isolation(config, project, port):
    services = config["services"]
    ports = [(name, p.get("host_ip"), int(p["published"]), p["target"], p["protocol"])
             for name, service in services.items() for p in service.get("ports", [])]
    if (config["name"] != project or set(services) != {"viewer", "proxy"}
            or ports != [("proxy", "127.0.0.1", port, 443, "tcp")]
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

        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = reserve.getsockname()[1]
            origin = f"https://localhost:{port}"
            override.write_text(f"""
services:
  viewer:
    environment:
      VIEWER_ORIGIN: "{origin}"
  proxy:
    ports: !override ["127.0.0.1:{port}:443"]
""")
            check_isolation(json.loads(compose("config", "--format", "json")), project, port)
        try:
            compose("up", "--detach", timeout=300)
            wait_for_gate(port)

            def read_key():
                return compose("exec", "-T", "--user", "10001:10001", "viewer", "cat", "/state/viewer.key").strip()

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
            override.write_text(override.read_text().replace("  proxy:", f"""
    command: ["--vault", "/vault", "--open", "{path}", "--sha256", "{digest}"]
    volumes:
      - type: bind
        source: "{sample / 'wiki'}"
        target: /vault/wiki
        read_only: true
        bind:
          create_host_path: false
  proxy:"""))
            check_isolation(json.loads(compose("config", "--format", "json")), project, port)
            compose("up", "--detach", "--wait")
            wait_for_gate(port)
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
            logs = compose("logs", "--no-color")
            assert key not in logs and replacement not in logs
            assert snapshot(sample) == before
        finally:
            compose("down", "--volumes", "--timeout", "5")
    print("Verified sign-in, read-only access and logout through Compose and Caddy.")


if __name__ == "__main__":
    main()
