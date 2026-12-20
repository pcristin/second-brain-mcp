"""SDK OAuth endpoints and browser-side owner pairing."""

import html

from mcp.server.auth.handlers.token import TokenHandler
from mcp.server.auth.handlers.metadata import MetadataHandler
from mcp.server.auth.middleware.client_auth import ClientAuthenticator
from mcp.server.auth.routes import build_metadata, cors_middleware, create_auth_routes
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from pydantic import AnyHttpUrl
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Route

from .personal_oauth import REVOCATION_REQUEST


PRIVATE_HEADERS = {
    "Cache-Control": "no-store", "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
}


def _mark_revocation(app):
    # The SDK loads refresh tokens for both /revoke and /token. Keep its
    # authentication, request limits and responses intact on both endpoints.
    async def marked(scope, receive, send):
        marker = REVOCATION_REQUEST.set(True)
        try:
            await app(scope, receive, send)
        finally:
            REVOCATION_REQUEST.reset(marker)

    return marked


def oauth_routes(provider):
    options = ClientRegistrationOptions(enabled=True, valid_scopes=["mcp"], default_scopes=["mcp"])
    routes = create_auth_routes(provider, AnyHttpUrl(provider.issuer),
                                client_registration_options=options,
                                revocation_options=RevocationOptions(enabled=True))
    metadata = build_metadata(AnyHttpUrl(provider.issuer), None, options, RevocationOptions(enabled=True))
    metadata.token_endpoint_auth_methods_supported = ["client_secret_post"]
    metadata.revocation_endpoint_auth_methods_supported = ["client_secret_post"]
    handler = TokenHandler(provider, ClientAuthenticator(provider))

    async def token(request):
        form = await request.form()
        if form.get("resource") != provider.resource:
            return JSONResponse({"error": "invalid_target", "error_description": "Second Brain resource required"},
                                status_code=400, headers=PRIVATE_HEADERS)
        return await handler.handle(request)

    routes = [route for route in routes if route.path not in ("/token", "/.well-known/oauth-authorization-server")]
    for route in routes:
        if route.path == "/revoke":
            route.app = _mark_revocation(route.app)
    routes.append(Route("/.well-known/oauth-authorization-server",
                        endpoint=cors_middleware(MetadataHandler(metadata).handle, ["GET", "OPTIONS"]),
                        methods=["GET", "OPTIONS"]))
    routes.append(Route("/token", endpoint=cors_middleware(token, ["POST", "OPTIONS"]),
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
        body = f'''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="3"><title>Second Brain</title>
<style>body{{font:16px system-ui;margin:64px auto;padding:24px;max-width:480px;color:#202124}}
code{{font-size:24px}}h1{{font-size:28px}}</style>
<h1>Second Brain</h1><p>Waiting for approval</p><p>Connection request: <code>{request_id}</code></p>
<p>Approve this request with your server administrator. It expires in 10 minutes.</p></html>'''
        return HTMLResponse(body, headers=PRIVATE_HEADERS)

    routes.append(Route("/oauth/pair/{browser_token}", pair, methods=["GET"]))
    return routes
