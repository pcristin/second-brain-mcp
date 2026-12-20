"""Personal bearer-token verification for the public MCP endpoint."""

import secrets

from mcp.server.auth.provider import AccessToken, TokenVerifier


MIN_BEARER_TOKEN_ENCODED_LENGTH = 32


def validate_bearer_tokens(
    primary: str,
    previous: str | None = None,
) -> tuple[str, str]:
    """Normalize and validate both bearer credentials without echoing them."""
    normalized_primary = primary.strip()
    if not normalized_primary:
        raise ValueError("SECOND_BRAIN_MCP_HTTP_TOKEN is required")
    if len(normalized_primary) < MIN_BEARER_TOKEN_ENCODED_LENGTH:
        raise ValueError(
            "SECOND_BRAIN_MCP_HTTP_TOKEN must be at least "
            f"{MIN_BEARER_TOKEN_ENCODED_LENGTH} characters"
        )

    if previous is None:
        return normalized_primary, ""
    normalized_previous = previous.strip()
    if len(normalized_previous) < MIN_BEARER_TOKEN_ENCODED_LENGTH:
        raise ValueError(
            "SECOND_BRAIN_MCP_HTTP_TOKEN_PREVIOUS must be at least "
            f"{MIN_BEARER_TOKEN_ENCODED_LENGTH} characters when configured"
        )
    return normalized_primary, normalized_previous


class StaticTokenVerifier(TokenVerifier):
    """Verify the current and optional previous personal bearer token."""

    def __init__(self, primary: str, previous: str | None = None) -> None:
        normalized_primary, normalized_previous = validate_bearer_tokens(
            primary,
            previous,
        )
        self._tokens = tuple(
            value
            for value in (normalized_primary, normalized_previous)
            if value
        )

    async def verify_token(self, token: str) -> AccessToken | None:
        matched = False
        for candidate in self._tokens:
            matched = secrets.compare_digest(token, candidate) or matched
        if not matched:
            return None
        return AccessToken(
            token="[redacted]",
            client_id="second-brain-personal",
            subject="owner",
            scopes=["mcp"],
        )
