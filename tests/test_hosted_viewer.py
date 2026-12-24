"""The hosted viewer's entire HTTP exchange stays on a disposable Unix socket."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import hashlib
from http.client import HTTPResponse
from http.cookies import SimpleCookie
from io import StringIO
import os
from pathlib import Path
import secrets
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from second_brain_mcp.wiki_reader import WikiReader
from second_brain_mcp.wiki_viewer import HostedViewerServer


HOST = "reader.example.org"
ORIGIN = "https://" + HOST
COOKIE = "__Secure-sb-viewer"
PATH = "wiki/decisions/trellis.md"
DENIED = range(400, 500)


class HostedViewerTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.directory = root / "run"
        self.directory.mkdir(mode=0o700)
        self.socket = self.directory / "reader.sock"
        self.key = root / "key"
        self.code = secrets.token_hex(32)
        self.key.write_text(self.code + "\n")
        self.key.chmod(0o600)
        self.page = root / PATH
        self.page.parent.mkdir(parents=True)
        self.page.write_text("---\ntitle: Night trellis\ntype: decision\nprivacy: personal\n"
                             "scope: garden\n---\nIdentify by touch.\n")
        self.digest = hashlib.sha256(self.page.read_bytes()).hexdigest()
        self.reader = WikiReader(root, scope="garden")

    def server(self, origin=ORIGIN):
        return HostedViewerServer(self.reader, PATH, self.digest, origin=origin,
                                  socket_path=self.socket, key_file=self.key)

    @contextmanager
    def running(self):
        with self.server() as server:
            self.assertTrue(self.socket.is_socket())
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                yield
            finally:
                server.shutdown()
                thread.join(timeout=2)
                self.assertFalse(thread.is_alive())
        self.assertFalse(self.socket.exists())

    def request(self, path="/viewer/", *, body=None, cookie=None, headers=None, extra=(),
                statuses=(200,), citation=False):
        fields = {"Host": HOST, "X-Forwarded-Proto": "https", "Cookie": cookie}
        if body is not None:
            fields.update({"Origin": ORIGIN, "Content-Length": str(len(body)),
                           "Content-Type": "application/x-www-form-urlencoded"})
        fields.update(headers or {})
        # Send headers and body together. On a denied Host the server may
        # already have closed the connection before a separate body write.
        method = "GET" if body is None else "POST"
        lines = [f"{method} {path} HTTP/1.1"]
        lines += [f"{name}: {value}" for name, value in [*fields.items(), *extra] if value is not None]
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(3)
            conn.connect(str(self.socket))
            conn.sendall("\r\n".join([*lines, "", body or ""]).encode())
            with HTTPResponse(conn) as response:
                response.begin()
                text = response.read().decode()
        self.assertIn(response.status, statuses)
        self.assertIn("no-store", response.getheader("Cache-Control", ""))
        self.assertFalse(self.code in text or self.code in str(response.headers))
        if cookie:
            self.assertFalse(cookie.split("=", 1)[1] in text)
        if response.status == 303:
            self.assertEqual(response.getheader("Location"), "/viewer/")
        if response.status == 200 and not citation:
            self.assertIn('action="/viewer/open"', text)
            self.assertIn('type="password"', text)
        for marker in ("Night trellis", "Identify by touch", PATH, self.digest):
            self.assertEqual(marker in text, citation)
        return response.headers

    def login(self):
        headers = self.request("/viewer/open", body="code=" + self.code, statuses=(303,))
        cookie = SimpleCookie(headers["Set-Cookie"])[COOKIE]
        self.assertTrue(cookie.value and cookie["secure"] and cookie["httponly"])
        self.assertFalse(cookie["domain"])
        self.assertEqual(cookie["samesite"].lower(), "strict")
        self.assertEqual(cookie["path"], "/viewer/")
        self.assertEqual(cookie["max-age"], "600")
        return cookie.OutputString(attrs=[])

    def test_private_cookie_logout_and_only_one_active_session(self):
        logs = StringIO()
        with redirect_stderr(logs), redirect_stdout(logs), self.running():
            self.request()
            self.request("/viewer/open", body="code=wrong", statuses=(403,))
            old = self.login()
            self.request(cookie=old, citation=True)
            current = self.login()
            self.assertFalse(current == old)
            self.request(cookie=old, statuses=(200, 401, 403))
            self.request("/viewer/logout", body="", headers={"Origin": None}, cookie=current, statuses=DENIED)
            self.request("/viewer/logout", body="", cookie=old, statuses=DENIED)
            self.request(cookie=current, citation=True)
            self.request("/viewer/logout", body="", cookie=current, statuses=(303,))
            self.request(cookie=current, statuses=(200, 401, 403))
        self.assertFalse(logs.getvalue())

    def test_restart_and_ten_minute_timeout_revoke_access(self):
        self.key.write_text(self.code)
        self.key.chmod(0o400)
        with self.running():
            old = self.login()
        with self.running():
            self.request(cookie=old, statuses=(200, 401, 403))
            new = self.login()
            self.request(cookie=new, citation=True)
            with patch("time.monotonic", return_value=time.monotonic() + 601):
                self.request(cookie=new, statuses=(200, 401, 403, 410))

    def test_unauthorized_or_ambiguous_requests_never_open_the_page(self):
        self.enterContext(self.running())
        cookie = self.login()
        with patch.object(WikiReader, "open_page") as read:
            self.request()
            self.request("/viewer/open", body="code=wrong", statuses=(403,))
            code = "code=" + self.code
            self.request("/viewer/open", body=code + "&" + code, statuses=DENIED)
            self.request("/viewer/open", body=code, headers={"Origin": None}, statuses=DENIED)
            self.request(cookie=cookie, headers={"Origin": ORIGIN},
                         extra=[("origin", ORIGIN)], statuses=DENIED)
            for name, value in (("Host", "other.invalid"), ("X-Forwarded-Proto", "http"),
                                ("Origin", "https://other.invalid")):
                with self.subTest(field=name):
                    for options in ({"headers": {name: value}}, {"extra": [(name.lower(), value)]}):
                        self.request(cookie=cookie, statuses=DENIED, **options)
                        self.request("/viewer/open", body=code, statuses=DENIED, **options)
            for name in ("Host", "X-Forwarded-Proto"):
                self.request(cookie=cookie, statuses=DENIED, headers={name: None})
            self.request(cookie=cookie, extra=[("Cookie", cookie)], statuses=(200, 400, 401, 403))
            self.request(cookie=cookie, headers={"Sec-Fetch-Site": "cross-site"}, statuses=DENIED)
            self.request(cookie=cookie, headers={"Sec-Fetch-Site": "cross-site",
                                                "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"})
            self.request(cookie=cookie + "; " + cookie, statuses=(200, 400, 401, 403))
            for path in ("/", "/open", "/viewer/?path=other.md", "/viewer/open", "/mcp"):
                self.request(path, cookie=cookie, statuses=DENIED)
            read.assert_not_called()

    def test_session_does_not_bypass_digest_or_visibility_checks(self):
        with self.running():
            cookie = self.login()
            note = self.page.read_text()
            self.page.write_text(note + "New text")
            self.request(cookie=cookie, statuses=(409,))
            self.page.write_text(note.replace("personal", "sensitive"))
            self.request(cookie=cookie, statuses=(404,))

    def test_refuse_unsafe_configuration_before_binding(self):
        def reject(origin=ORIGIN):
            with self.assertRaises((OSError, ValueError)):
                with self.server(origin):
                    self.fail("unsafe configuration accepted")
            self.assertFalse(self.socket.exists())

        for origin in ("http://" + HOST, ORIGIN + "/viewer/", "https://user@" + HOST,
                       ORIGIN + "?a=b", ORIGIN + "#fragment"):
            with self.subTest(origin=origin):
                reject(origin)
        self.directory.chmod(0o755)
        reject()
        self.directory.chmod(0o700)
        with patch("os.geteuid", return_value=os.geteuid() + 1):
            reject()
        self.key.chmod(0o640)
        reject()
        self.key.chmod(0o600)
        for malformed in ("", self.code[:-1], "z" * 64, self.code + "\n\n"):
            self.key.write_text(malformed)
            reject()
        self.key.write_text(self.code)
        original = self.key.rename(self.key.with_suffix(".real"))
        self.key.symlink_to(original)
        reject()
