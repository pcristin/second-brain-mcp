"""OAuth provider requiring an explicit local owner approval for every link."""

import hashlib
import secrets
import time
from contextvars import ContextVar
from urllib.parse import urlsplit

from mcp.server.auth.provider import (
    AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError,
    OAuthAuthorizationServerProvider, RefreshToken, RegistrationError, TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from .oauth_store import GrantEvent, OAuthStore, record_grant_event


ACCESS_TTL = 3600
REFRESH_TTL = 90 * 86400
PAIR_TTL = 600
CODE_TTL = 120
CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
REVOCATION_REQUEST = ContextVar("oauth_revocation_request", default=False)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def allowed_redirect(value):
    if str(value) == CLAUDE_CALLBACK:
        return True
    url = urlsplit(str(value))
    return (url.scheme == "https" and url.netloc == "chatgpt.com"
            and not url.query and not url.fragment
            and (url.path == "/connector_platform_oauth_redirect"
                 or (url.path.startswith("/connector/oauth/")
                     and url.path.removeprefix("/connector/oauth/")
                     and all(c.isascii() and (c.isalnum() or c in "-_")
                             for c in url.path.removeprefix("/connector/oauth/")))))


class PersonalOAuthProvider(OAuthAuthorizationServerProvider):
    def __init__(self, path, resource, legacy_verifier=None):
        from .runtime_config import https_origin

        if not resource.endswith("/mcp"):
            raise ValueError("Personal OAuth requires an HTTPS URL ending in /mcp")
        origin = https_origin(resource[:-4])
        if resource != origin + "/mcp":
            raise ValueError("OAuth requires a canonical HTTPS resource URL")
        self.store = OAuthStore(path)
        self.resource = resource
        self.issuer = origin + "/"
        self.legacy_verifier = legacy_verifier

    def open_enrollment(self):
        with self.store.transaction() as db:
            db.execute("DELETE FROM records WHERE kind='pending'")
            db.execute("UPDATE enrollment SET open_until=? WHERE id=1", (time.time() + PAIR_TTL,))

    def close_enrollment(self):
        with self.store.transaction() as db:
            db.execute("UPDATE enrollment SET open_until=0 WHERE id=1")
            db.execute("DELETE FROM records WHERE kind='pending'")

    @staticmethod
    def _enrollment_open(db):
        return db.execute("SELECT open_until>? FROM enrollment WHERE id=1", (time.time(),)).fetchone()[0]

    async def register_client(self, client_info):
        redirects = {str(uri) for uri in client_info.redirect_uris or ()}
        if (not client_info.client_id or not redirects or not all(map(allowed_redirect, redirects))
                or (CLAUDE_CALLBACK in redirects and len(redirects) != 1)):
            raise RegistrationError("invalid_redirect_uri", "Use only ChatGPT callbacks or the Claude callback")
        # Claude can register as a public client. Never extend this to ChatGPT
        # or rely on the client name supplied in the registration request.
        method = client_info.token_endpoint_auth_method
        if method != "client_secret_post" and not (method == "none" and redirects == {CLAUDE_CALLBACK}):
            raise RegistrationError("invalid_client_metadata", "Unsupported client authentication for this callback")
        if set((client_info.scope or "mcp").split()) != {"mcp"}:
            raise RegistrationError("invalid_client_metadata", "Only the mcp scope is available")
        with self.store.transaction() as db:
            if not self._enrollment_open(db):
                raise RegistrationError("invalid_client_metadata", "Owner must open OAuth enrollment locally")
            try:
                self.store.reserve(db, "client", 64)
            except ValueError as exc:
                raise RegistrationError("invalid_client_metadata", str(exc)) from exc
            self.store.put(db, "client", client_info.client_id,
                           client_info.model_dump(mode="json"), time.time() + PAIR_TTL)

    async def get_client(self, client_id):
        with self.store.transaction() as db:
            data = self.store.get(db, "client", client_id)
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def authorize(self, client, params):
        if params.resource != self.resource:
            raise AuthorizeError("invalid_target", "This grant is only for Second Brain")
        if params.scopes != ["mcp"]:
            raise AuthorizeError("invalid_scope", "Only the mcp scope is available")
        if len(params.code_challenge) != 43 or any(
                not c.isascii() or not (c.isalnum() or c in "-_") for c in params.code_challenge):
            raise AuthorizeError("invalid_request", "A valid S256 PKCE challenge is required")
        if not allowed_redirect(params.redirect_uri) or params.redirect_uri not in client.redirect_uris:
            raise AuthorizeError("invalid_request", "Unregistered callback")
        browser_token = secrets.token_urlsafe(32)
        key = digest(browser_token)
        with self.store.transaction() as db:
            if not self._enrollment_open(db):
                raise AuthorizeError("access_denied", "Owner must open OAuth enrollment locally")
            try:
                self.store.reserve(db, "pending", 32)
            except ValueError as exc:
                raise AuthorizeError("temporarily_unavailable", str(exc)) from exc
            self.store.put(db, "pending", key, {
                "id": key[:16], "client_id": client.client_id,
                "params": params.model_dump(mode="json"), "status": "pending",
                "expires": time.time() + PAIR_TTL,
            }, time.time() + PAIR_TTL)
        return self.issuer.rstrip("/") + "/oauth/pair/" + browser_token

    def pending(self, browser_token):
        with self.store.transaction() as db:
            return self.store.get(db, "pending", digest(browser_token))

    def approve(self, request_id, *, select_project=None):
        if len(request_id) != 16 or any(c not in "0123456789abcdef" for c in request_id):
            raise ValueError("Invalid pairing request ID")
        with self.store.transaction() as db:
            rows = db.execute("SELECT key FROM records WHERE kind='pending' AND expires>? "
                              "AND substr(key,1,16)=?", (time.time(), request_id)).fetchall()
            if len(rows) != 1:
                raise ValueError("Pairing request not found or expired")
            key = rows[0][0]
            data = self.store.get(db, "pending", key)
            if data["status"] != "pending":
                raise ValueError("Pairing request already approved")
            if not self._enrollment_open(db):
                raise ValueError("OAuth enrollment expired or closed; start linking again")
            client = self.store.get(db, "client", data["client_id"])
            if not client:
                raise ValueError("OAuth client registration expired; start linking again")
            # Only the local owner can supply a project. A registration and a
            # callback can both be shared by multiple independent grants.
            project_id = select_project(data["params"]["redirect_uri"]) if select_project else None
            if project_id:
                data["project_id"] = project_id
            self.store.put(db, "client", data["client_id"], client, time.time() + 365 * 86400)
            data["status"] = "approved"
            self.store.put(db, "pending", key, data, data["expires"])
            db.execute("UPDATE enrollment SET open_until=0 WHERE id=1")
            db.execute("DELETE FROM records WHERE kind='pending' AND key!=?", (key,))
        return project_id

    def complete(self, browser_token):
        with self.store.transaction() as db:
            data = self.store.get(db, "pending", digest(browser_token))
            if not data or data["status"] != "approved":
                return None
            self.store.consume(db, "pending", digest(browser_token))
            params = AuthorizationParams.model_validate(data["params"])
            code = secrets.token_urlsafe(32)
            record = AuthorizationCode(
                code=digest(code), client_id=data["client_id"], scopes=["mcp"],
                expires_at=time.time() + CODE_TTL, subject="owner",
                code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                resource=self.resource,
            )
            payload = record.model_dump(mode="json")
            if "project_id" in data:
                payload["project_id"] = data["project_id"]
            self.store.put(db, "code", record.code, payload, record.expires_at)
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state, iss=self.issuer)

    async def load_authorization_code(self, client, authorization_code):
        with self.store.transaction() as db:
            data = self.store.get(db, "code", digest(authorization_code))
        if not data or data["client_id"] != client.client_id:
            return None
        return AuthorizationCode.model_validate(data)

    def _issue(self, db, client_id, scopes, family, project_id=None):
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = int(time.time())
        project = {"project_id": project_id} if project_id else {}
        record = AccessToken(token=digest(access), client_id=client_id, scopes=scopes,
                             expires_at=now + ACCESS_TTL, resource=self.resource,
                             subject="owner", claims={"iss": self.issuer, **project})
        renewal = RefreshToken(token=digest(refresh), client_id=client_id, scopes=scopes,
                               expires_at=now + REFRESH_TTL, subject="owner")
        self.store.put(db, "access", record.token, record.model_dump(mode="json"), record.expires_at, family)
        self.store.put(db, "refresh", renewal.token, {**renewal.model_dump(mode="json"), **project},
                       renewal.expires_at, family)
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL,
                          refresh_token=refresh, scope=" ".join(scopes))

    async def exchange_authorization_code(self, client, authorization_code):
        if authorization_code.client_id != client.client_id:
            raise TokenError("invalid_grant", "Code belongs to a different client")
        with self.store.transaction() as db:
            code = self.store.consume(db, "code", authorization_code.code)
            if not code:
                raise TokenError("invalid_grant", "Code expired or already used")
            record_grant_event(db, GrantEvent.ISSUED)
            return self._issue(db, client.client_id, code["scopes"], secrets.token_hex(16), code.get("project_id"))

    async def load_refresh_token(self, client, refresh_token):
        with self.store.transaction() as db:
            data = self.store.get(db, "refresh", digest(refresh_token))
            if not data:
                replay = self.store.get(db, "spent_refresh", digest(refresh_token))
                if replay and replay["client_id"] == client.client_id:
                    db.execute("DELETE FROM records WHERE family=?", (replay["family"],))
                    record_grant_event(db, GrantEvent.CLIENT_REVOKED_SPENT if REVOCATION_REQUEST.get()
                                       else GrantEvent.REFRESH_REUSE)
        if not data or data["client_id"] != client.client_id:
            return None
        return RefreshToken.model_validate(data)

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        if refresh_token.client_id != client.client_id or not set(scopes).issubset(refresh_token.scopes):
            raise TokenError("invalid_grant", "Invalid refresh grant")
        with self.store.transaction() as db:
            row = db.execute("SELECT family FROM records WHERE kind='refresh' AND key=?",
                             (refresh_token.token,)).fetchone()
            data = self.store.consume(db, "refresh", refresh_token.token)
            if not data or not row:
                replay = self.store.get(db, "spent_refresh", refresh_token.token)
                if replay and replay["client_id"] == client.client_id:
                    db.execute("DELETE FROM records WHERE family=?", (replay["family"],))
                    record_grant_event(db, GrantEvent.REFRESH_CONFLICT)
                result = None
            else:
                db.execute("DELETE FROM records WHERE family=? AND kind IN ('access','refresh')", (row[0],))
                self.store.put(db, "spent_refresh", refresh_token.token,
                               {"client_id": client.client_id, "family": row[0]},
                               time.time() + REFRESH_TTL, row[0])
                record_grant_event(db, GrantEvent.ROTATED)
                result = self._issue(db, client.client_id, scopes, row[0], data.get("project_id"))
        if result is None:
            raise TokenError("invalid_grant", "Refresh token expired or already used")
        return result

    async def load_access_token(self, token):
        if self.legacy_verifier:
            legacy = await self.legacy_verifier.verify_token(token)
            if legacy:
                return legacy
        with self.store.transaction() as db:
            data = self.store.get(db, "access", digest(token))
        if not data or data["resource"] != self.resource or data["subject"] != "owner":
            return None
        return AccessToken.model_validate(data)

    async def revoke_token(self, token):
        with self.store.transaction() as db:
            row = db.execute("SELECT family FROM records WHERE key=? AND kind IN ('access','refresh')",
                             (token.token,)).fetchone()
            if row:
                db.execute("DELETE FROM records WHERE family=?", (row[0],))
                record_grant_event(db, GrantEvent.CLIENT_REVOKED)
