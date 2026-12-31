"""Exercise the HTTPS viewer with a disposable nginx, certificate and wiki."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from wiki_viewer import LAUNCH, ROOT, snapshot


def configure_proxy(root, address, backend):
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
        "-keyout", "server.key", "-out", "server.crt",
    ], cwd=root, stderr=subprocess.PIPE, check=True, timeout=15)
    locations = (ROOT / "deploy/nginx/wiki-viewer.inc").read_text()
    # Refuse to run the proxy if the template no longer targets our test socket.
    upstream = "proxy_pass http://unix:/run/second-brain-viewer/viewer.sock;"
    if upstream not in locations or locations.count("proxy_pass") != 1:
        raise RuntimeError("Expected a single replaceable viewer upstream")
    locations = locations.replace(upstream, f"proxy_pass http://unix:{backend};")
    # Keep the test independent of the host's nginx user, PID and writable paths.
    (root / "nginx.conf").write_text(f"""
daemon off;
master_process off;
pid nginx.pid;
events {{}}
http {{
    client_body_temp_path body;
    proxy_temp_path proxy;
    fastcgi_temp_path fastcgi;
    uwsgi_temp_path uwsgi;
    scgi_temp_path scgi;
    access_log requests.log;
    limit_req_zone $binary_remote_addr zone=second_brain_viewer:1m rate=20r/s;
    server {{
        listen {address} ssl;
        ssl_certificate server.crt;
        ssl_certificate_key server.key;
        {locations}
        location / {{ access_log off; return 404; }}
    }}
}}
""")


@contextmanager
def running(command, log, ready, **kwargs):
    with subprocess.Popen(command, stdout=log, stderr=log, **kwargs) as process:
        try:
            deadline = time.monotonic() + 10
            while not ready():
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError(f"{command[0]} did not start")
                time.sleep(0.05)
            yield
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    raise
                if process.returncode:
                    raise RuntimeError(f"{command[0]} exited unexpectedly")


def main():
    browser = (os.environ.get("CHROME_PATH") or shutil.which("google-chrome")
               or shutil.which("chromium") or shutil.which("chromium-browser"))
    if not browser or not os.access(browser, os.X_OK):
        raise SystemExit("Install Chrome or Chromium, or set CHROME_PATH to its executable.")
    with TemporaryDirectory(dir="/tmp") as directory:
        root = Path(directory)
        vault = root / "demo"
        vault.mkdir()
        backend = root / "viewer.sock"
        key = secrets.token_hex(32)
        key_file = root / "viewer.key"
        key_file.touch(mode=0o600)
        key_file.write_text(key + "\n")
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            host, port = reserve.getsockname()
            configure_proxy(root, f"{host}:{port}", backend)

        def ready():
            with socket.socket() as connection:
                return connection.connect_ex((host, port)) == 0

        origin = f"https://{host}:{port}"
        viewer = [sys.executable, "-S", "-c", LAUNCH, "scripts/view_wiki.py", "--demo",
                  "--https-origin", origin, "--socket", backend, "--key-file", key_file]
        env = dict(os.environ, TMPDIR=str(vault), SECOND_BRAIN_MCP_ENABLE_WRITE="1")
        proxy = ["nginx", "-p", directory + "/", "-e", "stderr", "-c", "nginx.conf"]
        with (
            (root / "output").open("wb") as log,
            running(viewer, log, backend.is_socket, cwd=ROOT, env=env),
            running(proxy, log, ready, cwd=root),
        ):
            before = snapshot(vault)
            page, = vault.rglob("*.md")
            data = dict(url=origin + "/viewer/", key=key, digest=hashlib.sha256(page.read_bytes()).hexdigest())
            subprocess.run(["node", Path(__file__).with_suffix(".cjs")], input=json.dumps(data),
                           text=True, check=True, env=dict(os.environ, CHROME_PATH=browser), timeout=60)
            assert before == snapshot(vault)
        assert not backend.exists() and not list(vault.iterdir())
        with (
            (root / "output").open("ab") as log,
            running([*viewer, "--browse"], log, backend.is_socket, cwd=ROOT, env=env),
            running(proxy, log, ready, cwd=root),
        ):
            before = snapshot(vault)
            replacement, = vault.rglob("2026-06-01-moonflower-clips.md")
            data = dict(url=origin + "/viewer/", key=key, browse=True,
                        source_digest=hashlib.sha256(replacement.read_bytes()).hexdigest())
            subprocess.run(["node", Path(__file__).with_suffix(".cjs")], input=json.dumps(data),
                           text=True, check=True, env=dict(os.environ, CHROME_PATH=browser), timeout=60)
            assert before == snapshot(vault)
        assert not backend.exists() and not list(vault.iterdir())
        assert not (root / "requests.log").read_bytes()
        assert key.encode() not in (root / "output").read_bytes()
    print("Verified HTTPS sign-in, bookmarked access, search, linked sources and session revocation.")


if __name__ == "__main__":
    main()
