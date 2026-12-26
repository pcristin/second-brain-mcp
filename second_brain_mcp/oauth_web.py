"""SDK OAuth endpoints and browser-side owner pairing."""

import html
from urllib.parse import urlsplit

from mcp.server.auth.handlers.metadata import MetadataHandler
from mcp.server.auth.handlers.revoke import RevocationHandler
from mcp.server.auth.handlers.token import TokenHandler
from mcp.server.auth.middleware.client_auth import ClientAuthenticator
from mcp.server.auth.routes import build_metadata, cors_middleware, create_auth_routes
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE, RequestBodyLimitMiddleware
from pydantic import AnyHttpUrl
from starlette.datastructures import FormData
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Route

from .personal_oauth import REVOCATION_REQUEST


PRIVATE_HEADERS = {
    "Cache-Control": "no-store", "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
}


def oauth_routes(provider):
    options = ClientRegistrationOptions(enabled=True, valid_scopes=["mcp"], default_scopes=["mcp"])
    routes = create_auth_routes(provider, AnyHttpUrl(provider.issuer),
                                client_registration_options=options,
                                revocation_options=RevocationOptions(enabled=True))
    metadata = build_metadata(AnyHttpUrl(provider.issuer), None, options, RevocationOptions(enabled=True))
    metadata.token_endpoint_auth_methods_supported = ["client_secret_post", "none"]
    metadata.revocation_endpoint_auth_methods_supported = ["client_secret_post", "none"]
    authenticator = ClientAuthenticator(provider)
    handler = TokenHandler(provider, authenticator)
    revocation = RevocationHandler(provider, authenticator)

    async def token(request):
        form = await request.form()
        if form.get("resource") != provider.resource:
            return JSONResponse({"error": "invalid_target", "error_description": "Second Brain resource required"},
                                status_code=400, headers=PRIVATE_HEADERS)
        return await handler.handle(request)

    async def revoke(request):
        # MCP 2.2.0 requires the nullable client_secret field on revocation
        # even for public clients. An empty value still fails SDK secret auth.
        form = await request.form()
        if "client_secret" not in form:
            request._form = FormData([*form.multi_items(), ("client_secret", "")])
        marker = REVOCATION_REQUEST.set(True)
        try:
            return await revocation.handle(request)
        finally:
            REVOCATION_REQUEST.reset(marker)

    routes = [route for route in routes if route.path not in ("/token", "/revoke", "/.well-known/oauth-authorization-server")]
    routes.append(Route("/.well-known/oauth-authorization-server",
                        endpoint=cors_middleware(MetadataHandler(metadata).handle, ["GET", "OPTIONS"]),
                        methods=["GET", "OPTIONS"]))
    for path, endpoint in (("/token", token), ("/revoke", revoke)):
        app = cors_middleware(endpoint, ["POST", "OPTIONS"])
        routes.append(Route(path, endpoint=RequestBodyLimitMiddleware(app, DEFAULT_MAX_REQUEST_BODY_SIZE),
                            methods=["POST", "OPTIONS"]))

    async def pair(request):
        browser_token = request.path_params["browser_token"]
        pending = provider.pending(browser_token)
        if not pending:
            return HTMLResponse("Connection request expired. Start linking again.",
                                status_code=410, headers=PRIVATE_HEADERS)
        redirect = provider.complete(browser_token)
        if redirect:
            return RedirectResponse(redirect, status_code=302, headers=PRIVATE_HEADERS)
        request_id = html.escape(pending["id"])
        callback_host = html.escape(urlsplit(pending["params"]["redirect_uri"]).hostname)
        body = f'''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="3"><title>Second Brain</title>
<style>body{{font:16px system-ui;margin:64px auto;padding:24px;max-width:480px;color:#202124}}
code{{font-size:24px}}h1{{font-size:28px}}</style>
<h1>Second Brain</h1><p>Waiting for approval</p>
<p>Approval will return you to <strong>{callback_host}</strong> and grant access to this vault.</p>
<p>Connection request: <code>{request_id}</code></p>
<p>Approve this ID locally only if you started the connection. The request expires in 10 minutes.</p></html>'''
        return HTMLResponse(body, headers=PRIVATE_HEADERS)

    routes.append(Route("/oauth/pair/{browser_token}", pair, methods=["GET"]))
    return routes
