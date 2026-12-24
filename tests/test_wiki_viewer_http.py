"""Exercise the citation viewer over real loopback sockets and a disposable wiki."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import hashlib
from http.client import HTTPConnection
from io import StringIO
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from second_brain_mcp.wiki_reader import WikiReader
from second_brain_mcp.wiki_viewer import ViewerServer


PATH = "wiki/decisions/markers.md"
NOTE = """---
title: Lunar trellis
type: decision
status: active
created: 2025-05-06
privacy: personal
scope: garden
---
Find the plants by touch.
"""
FORM = "application/x-www-form-urlencoded"


class ViewerHTTPTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp)
        self.page = self.root / PATH
        self.page.parent.mkdir(parents=True)
        self.page.write_text(NOTE)
        self.digest = hashlib.sha256(self.page.read_bytes()).hexdigest()
        self.page.with_name("other.md").write_text(NOTE.replace("Lunar trellis", "OtherCanary"))
        self.reader = WikiReader(self.root, scope="garden")

    @contextmanager
    def running(self):
        with ViewerServer(self.reader, PATH, self.digest, ttl=600) as server:
            host, port = server.server_address
            self.assertEqual(host, "127.0.0.1")
            self.assertEqual(server.origin, f"http://127.0.0.1:{port}")
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                yield server
            finally:
                server.shutdown()
                thread.join(timeout=2)
                self.assertFalse(thread.is_alive())

    def request(self, server, *, method="POST", path="/open", body=None,
                headers=None, extra=(), result="denied"):
        # Use putheader so tests can send duplicate fields without collapsing them.
        fields = {"Host": server.origin.removeprefix("http://")}
        if method == "POST":
            if body is None:
                body = urlencode({"code": server.code})
            fields.update({"Origin": server.origin, "Content-Type": FORM,
                           "Content-Length": str(len(body)), "Sec-Fetch-Site": "same-origin"})
        fields.update(headers or {})
        conn = HTTPConnection(*server.server_address, timeout=3)
        try:
            conn.putrequest(method, path, skip_host=True)
            for key, value in [*fields.items(), *extra]:
                if value is not None:
                    conn.putheader(key, value)
            conn.endheaders(body.encode() if body else None)
            response = conn.getresponse()
            text = response.read().decode()
        finally:
            conn.close()

        self.assertIn("no-store", response.getheader("Cache-Control", ""))
        self.assertFalse("Set-Cookie" in response.headers)
        self.assertFalse(server.code in text or server.code in str(response.headers))
        self.assertNotIn("OtherCanary", text)
        self.assertNotIn(str(self.root), text)
        if result == "denied":
            self.assertIn(response.status, range(400, 500))
        else:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "text/html")
            policy = response.getheader("Content-Security-Policy", "")
            rules = {parts[0]: parts[1:] for part in policy.split(";") if (parts := part.split())}
            self.assertEqual(rules.get("frame-ancestors"), ["'none'"])
            for key in ("script-src", "img-src", "font-src", "frame-src", "connect-src"):
                self.assertEqual(rules.get(key, rules.get("default-src")), ["'none'"], key)
        for value in ("Lunar trellis", "by touch", PATH, self.digest):
            if result == "citation":
                self.assertIn(value, text)
            else:
                self.assertNotIn(value, text)
        return text

    def test_authentication_is_required_for_each_read_and_no_logs_are_written(self):
        output = StringIO()
        with self.running() as server, redirect_stderr(output), redirect_stdout(output):
            gate = self.request(server, method="GET", path="/", result="gate")
            self.assertIn("<form", gate)
            self.request(server, body="")
            self.request(server, body="code=NotTheCode")
            self.request(server, body="code=%FF")
            self.request(server, result="citation")
            self.request(server, method="GET")
            self.request(server, result="citation", headers={"Sec-Fetch-Site": None})
        self.assertFalse(output.getvalue())

    def test_mismatched_or_ambiguous_authority_is_rejected_before_reading(self):
        foreign = "https://example.invalid"
        with self.running() as server, patch.object(WikiReader, "open_page") as read:
            for key, value in (("Origin", None), ("Origin", "null"), ("Origin", foreign),
                               ("Origin", server.origin + ".invalid"), ("Host", None),
                               ("Host", "example.invalid"), ("Host", "127.0.0.1"),
                               ("Sec-Fetch-Site", "cross-site"), ("Sec-Fetch-Site", "same-site")):
                with self.subTest(key=key, value=value):
                    self.request(server, headers={key: value})
            for key, value in (("host", "example.invalid"), ("ORIGIN", foreign),
                               ("Content-Length", "0"), ("Sec-Fetch-Site", "cross-site")):
                with self.subTest(duplicate=key):
                    self.request(server, extra=[(key, value)])
            self.request(server, method="GET", path="/", headers={"Host": "example.invalid"})
            read.assert_not_called()

    def test_invalid_request_bodies_never_reach_the_reader(self):
        with self.running() as server, patch.object(WikiReader, "open_page") as read:
            for headers in ({"Content-Length": None}, {"Content-Length": "-1"},
                            {"Content-Length": "257"}, {"Content-Type": None}):
                self.request(server, headers=headers)
            self.request(server, extra=[("Content-Type", FORM)])
            self.request(server, body="code=" + "a" * 256)
            self.request(server, body="other=" + server.code)
            read.assert_not_called()

    def test_only_the_pinned_citation_is_reachable_and_the_vault_is_unchanged(self):
        def snapshot():
            return {p: (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                    for p in self.root.rglob("*")}

        before = snapshot()
        with self.running() as server:
            code = urlencode({"code": server.code})
            self.request(server, body=code + "&" + code)
            self.request(server, body=code + "&path=wiki/decisions/other.md")
            self.request(server, headers={"Content-Type": "text/plain"})
            self.request(server, headers={"Transfer-Encoding": "chunked"})
            for path in ("/open?path=other.md", "/wiki/decisions/other.md", "/save", "/mcp"):
                with self.subTest(path=path):
                    self.request(server, path=path)
            for method in ("PUT", "PATCH", "DELETE", "OPTIONS"):
                with self.subTest(method=method):
                    self.request(server, method=method)
            self.request(server, result="citation")
        self.assertEqual(before, snapshot())

    def test_authorized_read_rechecks_digest_and_privacy(self):
        with self.running() as server:
            self.request(server, result="citation")
            self.page.write_text(NOTE + "RevisedCanary")
            self.assertNotIn("RevisedCanary", self.request(server))
            self.page.write_text(NOTE.replace("personal", "sensitive"))
            self.request(server)

    def test_expiration_and_restart_invalidate_credentials(self):
        with self.running() as first:
            old = first.code
            self.request(first, result="citation")
            with patch("time.monotonic", return_value=time.monotonic() + 601):
                self.request(first)
        with self.running() as second:
            self.request(second, body=urlencode({"code": old}))
            self.request(second, result="citation")

    def test_expired_during_read_never_returns_content(self):
        with self.running() as server:
            open_page = self.reader.open_page

            def slow_read(*args, **kwargs):
                page = open_page(*args, **kwargs)
                server.deadline = time.monotonic()
                return page

            with patch.object(WikiReader, "open_page", side_effect=slow_read):
                self.request(server)


class ViewerCommandTests(unittest.TestCase):
    def test_no_access_code_in_redirected_output_or_on_invalid_arguments(self):
        script = Path(__file__).resolve().parents[1] / "scripts/view_wiki.py"
        for args, message in [
            (["--demo"], "private terminal"),
            (["--demo", "--scope", "garden"], "--demo on its own"),
            (["--vault", ".", "--browse", "--open", PATH], "single citation"),
            (["--vault", ".", "--browse", "--sha256", "0" * 64], "single citation"),
            (["--vault", ".", "--scope", "garden", "--scope", "other"], "require --browse"),
            (["--vault", ".", "--open", PATH], "--sha256"),
            (["--demo", "--host", "0.0.0.0"], "unrecognized arguments"),
        ]:
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, "-S", script, *args],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 2)
                self.assertIn(message, result.stderr)
                self.assertFalse(result.stdout or "Access code:" in result.stderr)
