"""Short-lived loopback access to exactly one citation selected by the owner."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler
import re
import secrets
from socketserver import ThreadingTCPServer
import time
from urllib.parse import parse_qsl

from .viewer_page import CSP, citation, message, unlock
from .wiki_reader import WikiReader


class ViewerServer(ThreadingTCPServer):
    """One process, one pin, one random code. No ambient browser credentials."""

    # Bind the numeric address directly. HTTPServer also does a reverse DNS lookup.
    daemon_threads = True

    def __init__(self, reader: WikiReader, path: str, digest: str, *, ttl: int = 600):
        if not 0 < ttl <= 600:
            raise ValueError("invalid_lifetime")
        self.reader = reader
        self.path = path
        self.digest = digest
        self.code = secrets.token_urlsafe(16)
        self.deadline = time.monotonic() + ttl
        super().__init__(("127.0.0.1", 0), _Handler)
        self.authority = f"127.0.0.1:{self.server_address[1]}"
        self.origin = "http://" + self.authority

    @property
    def expired(self):
        return not self.code or time.monotonic() >= self.deadline

    def server_close(self):
        self.code = ""
        super().server_close()

    def handle_error(self, request, client_address):
        # A request or a filesystem exception could carry private data.
        pass


class _Handler(BaseHTTPRequestHandler):
    server: ViewerServer
    timeout = 5

    def log_message(self, *args):
        # Never log a requester-controlled path, header or request body.
        pass

    def _send(self, status, html=""):
        data = html.encode("utf-8")
        self.close_connection = True
        self.send_response_only(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store, private")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        # Preserve Origin on same-origin form posts. Never send a referrer off site.
        self.send_header("Referrer-Policy", "same-origin")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        # Includes parse errors and unsupported verbs. Do not reflect the input.
        self._send(405 if code == 501 else code)

    def _allowed(self, *, post=False):
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        sites = self.headers.get_all("Sec-Fetch-Site", [])
        return (
            self.request_version in {"HTTP/1.0", "HTTP/1.1"}
            and hosts == [self.server.authority]
            and (origins == [self.server.origin] or (not post and not origins))
            and (not sites or sites == ["same-origin"] or (not post and sites == ["none"]))
            and "Transfer-Encoding" not in self.headers
        )

    def do_GET(self):
        if not self._allowed():
            return self._send(403)
        if self.path != "/":
            return self._send(404)
        if self.server.expired:
            return self._expired()
        self._send(200, unlock())

    def _expired(self):
        self._send(410, message("Session ended", "Start the viewer again for a new access code."))

    def _code(self):
        types = self.headers.get_all("Content-Type", [])
        lengths = self.headers.get_all("Content-Length", [])
        if (len(types) != 1 or self.headers.get_content_type() != "application/x-www-form-urlencoded"
                or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,3}", lengths[0])):
            raise ValueError
        size = int(lengths[0])
        if not 1 <= size <= 256:
            raise ValueError
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise ValueError
        (key, code), = parse_qsl(raw.decode("ascii"), max_num_fields=1, strict_parsing=True)
        if key != "code" or not code.isascii():
            raise ValueError
        return code

    def do_POST(self):
        if not self._allowed(post=True):
            return self._send(403)
        if self.path != "/open":
            return self._send(404)
        try:
            code = self._code()
        except ValueError:
            return self._send(400)
        if self.server.expired:
            return self._expired()
        if not secrets.compare_digest(code, self.server.code):
            return self._send(403, unlock(invalid=True))
        try:
            page = self.server.reader.open_page(
                self.server.path, expected_content_sha256=self.server.digest)
        except ValueError as exc:
            if str(exc) == "source_changed":
                return self._send(409, message("Page changed", "Check the new citation before reopening it."))
            return self._send(404, message("Page unavailable", "Check the citation and its scope in your terminal."))
        html = citation(page)
        if self.server.expired:
            return self._expired()
        self._send(200, html)
