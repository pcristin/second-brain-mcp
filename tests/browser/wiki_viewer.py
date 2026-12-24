"""Drive the real terminal command and a headless browser with disposable data."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


ROOT = Path(__file__).resolve().parents[2]

# Fail the process on any attempt to contact a provider, even if the caller
# handles the exception. Only inbound browser connections are expected.
LAUNCH = """
import os, runpy, sys
def guard(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyaddr", "subprocess.Popen"}:
        os._exit(77)
sys.addaudithook(guard)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


@contextmanager
def viewer(root, *args):
    env = dict(os.environ, TMPDIR=str(root), SECOND_BRAIN_MCP_ENABLE_WRITE="1",
               SECOND_BRAIN_ROOT=str(root / "unused"))
    terminal, output = pty.openpty()
    try:
        with subprocess.Popen(
            [sys.executable, "-S", "-c", LAUNCH, "scripts/view_wiki.py", *args],
            cwd=ROOT, stderr=output, stdout=subprocess.PIPE, env=env,
        ) as process:
            try:
                data = b""
                deadline = time.monotonic() + 10
                while b"Press Ctrl+C" not in data:
                    if process.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError("Viewer did not start")
                    if select.select([terminal], [], [], 0.1)[0]:
                        data += os.read(terminal, 4096)
                url = re.search(rb"http://127\.0\.0\.1:(\d+)/", data)
                code = re.search(rb"Access code: ([\w-]+)", data)[1].decode()
                yield url[0].decode(), code
            finally:
                process.terminate()
                if process.wait(timeout=10) or process.stdout.read():
                    raise RuntimeError("Unexpected viewer exit or output")
        with socket.socket() as client:
            client.settimeout(2)
            assert client.connect_ex(("127.0.0.1", int(url[1]))) != 0
    finally:
        os.close(output)
        os.close(terminal)


def snapshot(root):
    return {file: (file.stat().st_mtime_ns, file.read_bytes() if file.is_file() else None)
            for file in root.rglob("*")}


def browse(url, code, root, page, previous=None):
    data = dict(url=url, code=code, previous=previous, path=page.relative_to(root).as_posix(),
                digest=hashlib.sha256(page.read_bytes()).hexdigest())
    # Never put a credential in command arguments, environment or test output.
    subprocess.run(["node", Path(__file__).with_suffix(".cjs")], input=json.dumps(data),
                   check=True, text=True, timeout=60)


def main():
    browser = (os.environ.get("CHROME_PATH") or shutil.which("google-chrome")
               or shutil.which("chromium") or shutil.which("chromium-browser"))
    if not browser or not os.access(browser, os.X_OK):
        raise SystemExit("Install Chrome or Chromium, or set CHROME_PATH to its executable.")
    os.environ["CHROME_PATH"] = browser
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        with viewer(root, "--demo") as (url, first):
            page, = root.rglob("*.md")
            before = snapshot(root)
            browse(url, first, page.parents[2], page)
            assert before == snapshot(root)
        assert not list(root.iterdir())

        path = "wiki/decisions/field-notes.md"
        page = root / path
        page.parent.mkdir(parents=True)
        page.write_text("""---
title: Field notes
type: decision
privacy: personal
scope: garden
status: active
---
<script>document.body.remove()</script>
<img src="https://example.invalid/pixel">
[link](javascript:alert(1)) ![image](https://example.invalid/picture)
~~~text
""" + "a" * 500 + "\n~~~\n", encoding="utf-8")
        digest = hashlib.sha256(page.read_bytes()).hexdigest()
        before = snapshot(root)
        with viewer(root, "--vault", str(root), "--scope", "garden",
                    "--open", path, "--sha256", digest) as (url, second):
            browse(url, second, root, page, previous=first)
        assert before == snapshot(root)
    print("Verified browser demo, scoped citation, read-only access and shutdown.")


if __name__ == "__main__":
    main()
