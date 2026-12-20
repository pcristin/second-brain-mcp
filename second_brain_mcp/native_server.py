"""Native official-SDK Streamable HTTP daemon."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
import ipaddress
import math
import os
from pathlib import Path
import time
from urllib.parse import urlsplit

from mcp.server.auth.settings import AuthSettings
from mcp.server.auth.provider import ProviderTokenVerifier, TokenVerifier
from mcp.server.auth.middleware.bearer_auth import BearerAuthBackend
from mcp.server.streamable_http_manager import RequestBodyLimitMiddleware, StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send
import uvicorn

from .auth import StaticTokenVerifier, validate_bearer_tokens
from .mcp_adapter import create_sdk_server
from .metrics import record_metric
from .vault import Vault
from .runtime_config import https_origin, vault_root
from .security_audit import append_security_event, request_fields, authenticated_fields
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_PATH = "/mcp"
DEFAULT_MAX_CONCURRENCY = 8
DEFAULT_SESSION_IDLE_TIMEOUT_SECONDS: float | None = None
MIN_SESSION_IDLE_TIMEOUT_SECONDS = 0.1
MAX_SESSION_IDLE_TIMEOUT_SECONDS = 86400.0
MAX_REQUEST_BODY_SIZE = 1024 * 1024
TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


class _McpBodyBeforeAuthMiddleware:
    """Authenticate complete bounded uploads, without buffering responses."""

    def __init__(self, app: ASGIApp, *, path: str, verifier: TokenVerifier) -> None:
        self.app = app
        self.path = path
        self.buffered = RequestBodyLimitMiddleware(app, MAX_REQUEST_BODY_SIZE)
        self.auth_backend = BearerAuthBackend(verifier)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (scope["type"] == "http" and scope.get("path") == self.path
                and scope.get("method") == "POST"
                and Headers(scope=scope).get("authorization", "").lower().startswith("bearer ")):
            # Reject invalid credentials before reading; SDK authenticates again after buffering.
            authenticated = await self.auth_backend.authenticate(HTTPConnection(scope))
            if authenticated:
                if "second_brain_audit" in scope:
                    scope["second_brain_audit"].update(authenticated_fields({"user": authenticated[1]}))
                await self.buffered(scope, receive, send)
            else:
                await self.app(scope, receive, send)
        else:
            await self.app(scope, receive, send)


def _http_error(status: int) -> str:
    if status < 400:
        return ""
    if status == 401:
        return "unauthorized"
    if status == 403:
        return "forbidden"
    if status < 500:
        return "client_error"
    return "server_error"


class _HttpRequestMetricsMiddleware:
    """Measure the SDK endpoint without inspecting MCP request data."""

    def __init__(self, app: ASGIApp, *, root: Path, path: str) -> None:
        self.app = app
        self.root = root
        self.path = path

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http" or scope.get("path") != self.path:
            await self.app(scope, receive, send)
            return

        scope["second_brain_audit"] = request_fields(scope)
        started = time.monotonic()
        response_bytes = 0
        request_bytes = 0
        response_status: int | None = None

        async def observe_response(message: Message) -> None:
            nonlocal response_status, response_bytes
            if message["type"] == "http.response.start":
                response_status = int(message["status"])
                message = dict(message)
                message["headers"] = list(message.get("headers", [])) + [
                    (b"x-second-brain-request-id", scope["second_brain_audit"]["request_id"].encode())
                ]
            elif message["type"] == "http.response.body":
                response_bytes += len(message.get("body", b""))
            scope["second_brain_audit"].update(response_bytes=response_bytes, request_bytes=request_bytes)
            await send(message)

        async def observe_request() -> Message:
            nonlocal request_bytes
            message = await receive()
            request_bytes += len(message.get("body", b""))
            scope["second_brain_audit"]["request_bytes"] = request_bytes
            return message

        try:
            await self.app(scope, observe_request, observe_response)
        except asyncio.CancelledError:
            self._record(scope, 499, started, error="cancelled")
            raise
        except Exception:
            status = response_status or 500
            self._record(scope, status, started, error="server_error")
            raise
        else:
            status = response_status or 500
            self._record(scope, status, started, error=_http_error(status))

    def _record(
        self,
        scope: Scope,
        status: int,
        started: float,
        *,
        error: str,
    ) -> None:
        fields = dict(scope.get("second_brain_audit", {}))
        if "user" in scope:
            fields.update(authenticated_fields(scope))
        fields.setdefault("auth_state", "not_authenticated" if status == 401 else "unknown")
        append_security_event(self.root, "http_request", **fields, status=status,
                              ok=status < 400 and not error, error_code=error,
                              duration_ms=int((time.monotonic() - started) * 1000))
        record_metric(
            self.root,
            "http_request",
            request_id=fields.get("request_id", ""),
            method=str(scope.get("method") or "unknown"),
            path=self.path,
            status=status,
            ok=status < 400 and not error,
            error=error,
            error_code=error,
            duration_ms=int((time.monotonic() - started) * 1000),
        )


def _parse_int(environ: Mapping[str, str], name: str, default: int) -> int:
    raw = environ.get(name, str(default)).strip()
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _parse_bool(environ: Mapping[str, str], name: str) -> bool:
    return environ.get(name, "0").strip().lower() in TRUE_VALUES


def _parse_float(
    environ: Mapping[str, str], name: str, default: float
) -> float:
    raw = environ.get(name, str(default)).strip()
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    return value


@dataclass(frozen=True)
class NativeServerSettings:
    root: Path
    host: str
    port: int
    path: str
    write_enabled: bool
    openai_enabled: bool
    max_concurrency: int
    session_idle_timeout_seconds: float | None
    public_url: str
    token: str
    previous_token: str
    oauth_state_path: Path | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> NativeServerSettings:
        """Build the complete runtime configuration from environment values."""
        token, previous_token = validate_bearer_tokens(
            environ.get("SECOND_BRAIN_MCP_HTTP_TOKEN", ""),
            environ.get("SECOND_BRAIN_MCP_HTTP_TOKEN_PREVIOUS"),
        )

        host = environ.get("SECOND_BRAIN_MCP_HOST", DEFAULT_HOST).strip()
        if host != DEFAULT_HOST:
            raise ValueError("SECOND_BRAIN_MCP_HOST must be 127.0.0.1")

        path = environ.get("SECOND_BRAIN_MCP_PATH", DEFAULT_PATH).strip()
        if path != DEFAULT_PATH:
            raise ValueError("SECOND_BRAIN_MCP_PATH must be /mcp")

        port = _parse_int(environ, "SECOND_BRAIN_MCP_PORT", DEFAULT_PORT)
        if not 1 <= port <= 65535:
            raise ValueError("SECOND_BRAIN_MCP_PORT must be in 1..65535")

        max_concurrency = _parse_int(
            environ,
            "SECOND_BRAIN_MCP_MAX_CONCURRENCY",
            DEFAULT_MAX_CONCURRENCY,
        )
        if not 1 <= max_concurrency <= 32:
            raise ValueError(
                "SECOND_BRAIN_MCP_MAX_CONCURRENCY must be in 1..32"
            )

        session_idle_timeout_seconds = DEFAULT_SESSION_IDLE_TIMEOUT_SECONDS
        if "SECOND_BRAIN_MCP_SESSION_IDLE_TIMEOUT_SECONDS" in environ:
            session_idle_timeout_seconds = _parse_float(
                environ,
                "SECOND_BRAIN_MCP_SESSION_IDLE_TIMEOUT_SECONDS",
                0.0,
            )
            if not (
                MIN_SESSION_IDLE_TIMEOUT_SECONDS
                <= session_idle_timeout_seconds
                <= MAX_SESSION_IDLE_TIMEOUT_SECONDS
            ):
                raise ValueError(
                    "SECOND_BRAIN_MCP_SESSION_IDLE_TIMEOUT_SECONDS must be in "
                    "0.1..86400"
                )

        return cls(
            root=vault_root(environ),
            host=host,
            port=port,
            path=path,
            write_enabled=_parse_bool(
                environ, "SECOND_BRAIN_MCP_ENABLE_WRITE"
            ),
            openai_enabled=_parse_bool(
                environ, "SECOND_BRAIN_MCP_ENABLE_OPENAI"
            ),
            max_concurrency=max_concurrency,
            session_idle_timeout_seconds=session_idle_timeout_seconds,
            public_url=(https_origin(environ["SECOND_BRAIN_MCP_PUBLIC_URL"].strip())
                        if "SECOND_BRAIN_MCP_PUBLIC_URL" in environ
                        else f"http://{host}:{port}"),
            token=token,
            previous_token=previous_token,
            oauth_state_path=(Path(environ["SECOND_BRAIN_MCP_OAUTH_STATE_PATH"])
                              if environ.get("SECOND_BRAIN_MCP_OAUTH_STATE_PATH") else None),
        )


async def _healthz(request: Request) -> Response:
    client_host = request.client.host if request.client else ""
    try:
        is_loopback = ipaddress.ip_address(client_host).is_loopback
    except ValueError:
        is_loopback = False
    if not is_loopback:
        return Response(status_code=403)
    return JSONResponse({"status": "ok"})


def _configure_session_idle_timeout(
    sdk_server: object,
    timeout_seconds: float | None,
) -> None:
    """Adapt the pinned SDK manager without reimplementing its app factory."""
    manager = getattr(sdk_server, "_session_manager", None)
    if (
        type(manager) is not StreamableHTTPSessionManager
        or manager.app is not sdk_server
        or manager.stateless is not False
        or manager.session_idle_timeout is not None
        or not isinstance(manager._server_instances, dict)
        or not isinstance(manager._session_owners, dict)
    ):
        raise RuntimeError("incompatible MCP SDK session manager")
    if timeout_seconds is not None:
        manager.session_idle_timeout = timeout_seconds


def create_app(
    settings: NativeServerSettings,
    vault: Vault | None = None,
) -> Starlette:
    """Compose the stateful official SDK Streamable HTTP application."""
    active_vault = vault or Vault(
        settings.root,
        write_enabled=settings.write_enabled,
        openai_enabled=settings.openai_enabled,
    )
    sdk_server = create_sdk_server(
        active_vault,
        max_concurrency=settings.max_concurrency,
    )
    verifier = StaticTokenVerifier(
        settings.token,
        settings.previous_token or None,
    )
    custom_routes = [Route("/healthz", _healthz)]
    oauth_provider = None
    if settings.oauth_state_path:
        from .personal_oauth import PersonalOAuthProvider
        from .oauth_web import oauth_routes

        oauth_provider = PersonalOAuthProvider(
            settings.oauth_state_path, settings.public_url.rstrip("/") + settings.path, verifier,
        )
        verifier = ProviderTokenVerifier(oauth_provider)
        custom_routes.extend(oauth_routes(oauth_provider))
    public_origin = (
        None if settings.public_url == f"http://{settings.host}:{settings.port}"
        else https_origin(settings.public_url)
    )
    transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[
            "127.0.0.1:*",
            "localhost:*",
            "[::1]:*",
            *([urlsplit(public_origin).netloc] if public_origin else []),
        ],
        allowed_origins=[
            "http://127.0.0.1:*",
            "http://localhost:*",
            "http://[::1]:*",
            *([public_origin] if public_origin else []),
        ],
    )
    auth = AuthSettings(
        issuer_url=oauth_provider.issuer if oauth_provider else settings.public_url,
        resource_server_url=(settings.public_url.rstrip("/") + settings.path
                             if oauth_provider else None),
        required_scopes=["mcp"],
    )
    app = sdk_server.streamable_http_app(
        streamable_http_path=settings.path,
        json_response=False,
        stateless_http=False,
        session_idle_timeout=None,
        max_request_body_size=MAX_REQUEST_BODY_SIZE,
        transport_security=transport_security,
        host=DEFAULT_HOST,
        auth=auth,
        token_verifier=verifier,
        custom_starlette_routes=custom_routes,
    )
    app.state.personal_oauth = oauth_provider
    _configure_session_idle_timeout(
        sdk_server,
        settings.session_idle_timeout_seconds,
    )
    app.add_middleware(_McpBodyBeforeAuthMiddleware, path=settings.path, verifier=verifier)
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=["127.0.0.1"])
    app.add_middleware(
        _HttpRequestMetricsMiddleware,
        root=active_vault.root,
        path=settings.path,
    )
    from .runtime_inventory import runtime_inventory
    append_security_event(active_vault.root, "runtime_start", inventory=runtime_inventory(active_vault.root))
    return app


def main() -> int:
    """Run the loopback-only Uvicorn daemon from environment settings."""
    settings = NativeServerSettings.from_env(os.environ)
    app = create_app(settings)
    from . import local_answers, local_reader, local_reranker, local_discovery, local_translation
    from .answer_routing import provider
    from .provider_config import ProviderPolicy
    if settings.openai_enabled and ProviderPolicy.rerank_enabled() and local_reranker.directory():
        local_reranker.load(local_reranker.directory())
    if provider() == "luna" and local_answers.enabled():
        local_reader.load(local_reader.directory())
    if local_discovery.directory():
        local_discovery.load(local_discovery.directory())
        if local_translation.directory():
            local_translation.load(local_translation.directory())
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        workers=1,
        access_log=False,
        proxy_headers=False,
        forwarded_allow_ips="127.0.0.1",
        timeout_graceful_shutdown=300,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
