"""Read-only wiki browser for a private terminal or trusted HTTPS proxy."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler
import os
from pathlib import Path
import re
import secrets
from socketserver import ThreadingTCPServer, ThreadingUnixStreamServer
import stat
from threading import Lock
import time
from urllib.parse import parse_qsl, urlsplit

from .runtime_config import https_origin
from .viewer_index import ViewerIndex
from .viewer_navigation import Navigation
from .viewer_page import citation, content_policy, message, unlock
from .wiki_reader import WikiReader


_TTL = 600


class _Sessions:
    """Only a successful login allocates navigation history. Never share it across logins."""

    def _setup(self, reader, path, digest, key, *, hosted):
        self.reader, self.path, self.digest = reader, path, digest
        self.browse = isinstance(reader, ViewerIndex)
        if self.browse and (path is not None or digest is not None):
            raise ValueError("mixed_viewer_modes")
        self.hosted = hosted
        # Cookies ignore ports. Restrict loopback cookies to a fresh path per launch.
        self.base = "/viewer/" if hosted else f"/{secrets.token_hex(16)}/"
        self.cookie = "__Secure-sb-viewer" if hosted else "sb-local-viewer"
        self._key = key
        self._lock = Lock()
        self._expiry = 0
        self._forget()

    def _forget(self):
        self._session = ""
        self._navigation = None

    def _close(self):
        with self._lock:
            self._key = ""
            self._forget()

    def sign_in(self, key):
        with self._lock:
            if not self._key or not secrets.compare_digest(key, self._key):
                return None
            self._session = secrets.token_urlsafe(32)
            self._expiry = time.monotonic() + _TTL
            if self.browse:
                self._navigation = Navigation(self.reader, self.base)
            return self._session

    def service_actions(self):
        # Drop search terms when an idle hosted session reaches its deadline.
        with self._lock:
            if self._session and time.monotonic() >= self._expiry:
                self._forget()

    def check_session(self, token, *, revoke=False):
        valid, _ = self.session_state(token, revoke=revoke)
        return valid

    def session_state(self, token, *, revoke=False):
        with self._lock:
            if time.monotonic() >= self._expiry:
                self._forget()
            if not self._session or not secrets.compare_digest(token, self._session):
                return False, None
            if revoke:
                self._forget()
            return True, self._navigation


class ViewerServer(_Sessions, ThreadingTCPServer):
    """One terminal code for at most ten minutes. Local pins need no cookies."""

    # Bind the numeric address directly. HTTPServer also does a reverse DNS lookup.
    daemon_threads = True

    def __init__(self, reader: WikiReader | ViewerIndex, path: str | None, digest: str | None, *, ttl: int = 600):
        if not 0 < ttl <= 600:
            raise ValueError("invalid_lifetime")
        self.code = secrets.token_urlsafe(16)
        self._setup(reader, path, digest, self.code, hosted=False)
        self.deadline = time.monotonic() + ttl
        super().__init__(("127.0.0.1", 0), _SessionHandler if self.browse else _Handler)
        self.authority = f"127.0.0.1:{self.server_address[1]}"
        self.origin = "http://" + self.authority

    @property
    def expired(self):
        return not self.code or time.monotonic() >= self.deadline

    def server_close(self):
        self.code = ""
        self._close()
        super().server_close()

    def handle_error(self, request, client_address):
        # A request or a filesystem exception could carry private data.
        pass


class _BaseHandler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        # Never log a requester-controlled path, header or request body.
        pass

    def _send(self, status, html="", *, headers=()):
        data = html.encode("utf-8")
        self.close_connection = True
        self.send_response_only(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store, private")
        self.send_header("Content-Security-Policy", content_policy(html))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        # Preserve Origin on same-origin form posts. Never send a referrer off site.
        self.send_header("Referrer-Policy", "same-origin")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        # Includes parse errors and unsupported verbs. Do not reflect the input.
        self._send(405 if code == 501 else code)

    def _allowed(self, *, post=False, landing=False):
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        sites = self.headers.get_all("Sec-Fetch-Site", [])
        return (
            self.request_version in {"HTTP/1.0", "HTTP/1.1"}
            and self.requestline.split()[1] == self.path
            and hosts == [self.server.authority]
            and (origins == [self.server.origin] or (not post and not origins))
            and (not sites or sites == ["same-origin"] or (not post and sites == ["none"])
                 or (landing and not origins and sites in (["same-site"], ["cross-site"])))
            and "Transfer-Encoding" not in self.headers
        )

    def _form(self, fields, limit, *alternatives):
        types = self.headers.get_all("Content-Type", [])
        lengths = self.headers.get_all("Content-Length", [])
        if (len(types) != 1 or self.headers.get_content_type() != "application/x-www-form-urlencoded"
                or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,4}", lengths[0])):
            raise ValueError
        size = int(lengths[0])
        if not 1 <= size <= limit:
            raise ValueError
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise ValueError
        shapes = (fields, *alternatives)
        pairs = parse_qsl(raw.decode("ascii"), max_num_fields=max(map(len, shapes)), strict_parsing=True,
                          keep_blank_values=True, errors="strict")
        keys = {key for key, _ in pairs}
        if len(keys) != len(pairs) or keys not in shapes:
            raise ValueError
        return dict(pairs)

    def _code(self):
        code = self._form({"code"}, 256)["code"]
        if not code or not code.isascii():
            raise ValueError
        return code

    def _read(self, *, hosted=False):
        try:
            page = self.server.reader.open_page(
                self.server.path, expected_content_sha256=self.server.digest)
        except ValueError as exc:
            if str(exc) == "source_changed":
                return self._send(409, message("Page changed", "Check the new citation before reopening it.",
                                               hosted=hosted))
            return self._send(404, message("Page unavailable", "Check the citation and its scope in your terminal.",
                                           hosted=hosted))
        html = citation(page, hosted=hosted)
        if not self._authorized():
            return self._expired()
        self._send(200, html)


class _Handler(_BaseHandler):
    server: ViewerServer

    def _authorized(self):
        return not self.server.expired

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
        self._read()


def _viewer_key(path):
    """Read only a private, owner-controlled file, including a systemd credential."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) not in {0o400, 0o600} or info.st_nlink != 1):
            raise ValueError("unsafe_viewer_key")
        data = handle.read(66)
    if not re.fullmatch(rb"[0-9a-f]{64}\n?", data):
        raise ValueError("invalid_viewer_key")
    return data.rstrip(b"\n").decode("ascii")


class HostedViewerServer(_Sessions, ThreadingUnixStreamServer):
    """One owner, one current browser session, no public TCP listener."""

    daemon_threads = True

    def __init__(self, reader: WikiReader | ViewerIndex, path: str | None, digest: str | None, *,
                 origin: str, socket_path: Path, key_file: Path):
        parsed = urlsplit(https_origin(origin))
        port = "" if parsed.port in {None, 443} else f":{parsed.port}"
        self.authority = parsed.hostname + port
        self.origin = "https://" + self.authority
        self._setup(reader, path, digest, _viewer_key(key_file), hosted=True)
        parent = socket_path.parent.lstat()
        if (not socket_path.is_absolute() or not stat.S_ISDIR(parent.st_mode)
                or parent.st_uid != os.geteuid() or parent.st_mode & 0o027):
            raise ValueError("unsafe_socket_directory")
        self._socket_path = socket_path
        self._bound = None
        super().__init__(str(socket_path), _SessionHandler)

    def server_bind(self):
        super().server_bind()
        self._bound = self._socket_path.lstat()
        self._socket_path.chmod(0o660)

    def server_close(self):
        self._close()
        super().server_close()
        if self._bound:
            try:
                if os.path.samestat(self._bound, self._socket_path.lstat()):
                    self._socket_path.unlink()
            except FileNotFoundError:
                pass
            self._bound = None

    def handle_error(self, request, client_address):
        # Never write private exception data to the service journal.
        pass

class _SessionHandler(_BaseHandler):
    server: ViewerServer | HostedViewerServer

    @property
    def _landing(self):
        return "/viewer/" if self.server.hosted else "/"

    def _allowed(self, *, post=False, landing=False):
        return (super()._allowed(post=post, landing=landing)
                and (not self.server.hosted or self.headers.get_all("X-Forwarded-Proto", []) == ["https"]))

    def _authorized(self, *, revoke=False):
        # Reject ambiguous cookies instead of choosing the first or last one.
        tokens = []
        for header in self.headers.get_all("Cookie", []):
            for field in header.split(";"):
                name, _, value = field.strip().partition("=")
                if name == self.server.cookie:
                    tokens.append(value)
        if len(tokens) != 1 or not tokens[0].isascii():
            return False
        if not self.server.hosted and self.server.expired:
            return False
        valid, self.navigation = self.server.session_state(tokens[0], revoke=revoke)
        return valid

    def _redirect(self, token=""):
        secure = "Secure; " if self.server.hosted else ""
        cookie = (f"{self.server.cookie}={token}; Path={self.server.base}; Max-Age={_TTL if token else 0}; "
                  f"{secure}HttpOnly; SameSite=Strict")
        destination = self.server.base if token else self._landing
        self._send(303, headers=(("Location", destination), ("Set-Cookie", cookie)))

    def _expired(self, *, invalid=False):
        if not self.server.hosted and self.server.expired:
            return self._send(410, message("Session ended", "Start the viewer again for a new access code."))
        self._send(403 if invalid else 200, unlock(hosted=self.server.hosted, invalid=invalid,
                                                  browse=self.server.browse))

    def do_GET(self):
        # A link from another site may reach the public sign-in screen only.
        landing = (self.server.hosted
                   and self.headers.get_all("Sec-Fetch-Site") in (["same-site"], ["cross-site"])
                   and self.headers.get_all("Sec-Fetch-Mode") == ["navigate"]
                   and self.headers.get_all("Sec-Fetch-Dest") == ["document"])
        if not self._allowed(landing=landing):
            return self._send(403)
        if not self.server.hosted and self.path == "/":
            return self._expired()
        path, sep, view = self.path.partition("?v=")
        if path != self.server.base or (sep and (not self.server.browse or not re.fullmatch("[0-9a-f]{32}", view))):
            return self._send(404)
        if landing or not self._authorized():
            return self._expired()
        if not self.server.browse:
            return self._read(hosted=True)
        status, html = self.navigation.render(view)
        if not self._authorized():
            return self._expired()
        self._send(status, html)

    def do_POST(self):
        if not self._allowed(post=True):
            return self._send(403)
        if self.path == self.server.base + "logout":
            if not self._authorized(revoke=True):
                return self._send(403)
            return self._redirect()
        if self.server.browse and self.path == self.server.base + "search":
            if not self._authorized():
                return self._send(403, unlock(hosted=self.server.hosted, browse=True))
            try:
                search = {"query", "scope", "kind"}
                fields = self._form(search, 4096, search | {"view"}, {"view", "page"}, {"view", "as_of"})
                if "as_of" in fields:
                    location = self.navigation.check_decision(**fields)
                elif "page" in fields:
                    location = self.navigation.jump(**fields)
                else:
                    location = self.navigation.search(**fields)
            except ValueError:
                return self._send(400)
            return self._send(303, headers=(("Location", location),))
        if self.path != self._landing + "open":
            return self._send(404)
        try:
            code = self._code()
        except ValueError:
            return self._send(400)
        if not self.server.hosted and self.server.expired:
            return self._expired()
        token = self.server.sign_in(code)
        if token is None:
            return self._expired(invalid=True)
        self._redirect(token)
