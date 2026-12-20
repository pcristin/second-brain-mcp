"""Authentication behavior for the native MCP server."""

import secrets
import unittest
from unittest.mock import call, patch

from second_brain_mcp.auth import StaticTokenVerifier


PRIMARY_TOKEN = "p" * 32
PREVIOUS_TOKEN = "r" * 32
LONG_TOKEN = "l" * 48


class StaticTokenVerifierTests(unittest.IsolatedAsyncioTestCase):
    async def test_accepts_primary_and_previous_tokens_without_exposing_bearer(self) -> None:
        verifier = StaticTokenVerifier(PRIMARY_TOKEN, PREVIOUS_TOKEN)

        primary = await verifier.verify_token(PRIMARY_TOKEN)
        previous = await verifier.verify_token(PREVIOUS_TOKEN)

        self.assertIsNotNone(primary)
        self.assertIsNotNone(previous)
        self.assertEqual(primary.token, "[redacted]")
        self.assertEqual(primary.client_id, "second-brain-personal")
        self.assertEqual(primary.subject, "owner")
        self.assertEqual(primary.scopes, ["mcp"])

    async def test_rejects_wrong_token(self) -> None:
        verifier = StaticTokenVerifier(PRIMARY_TOKEN, PREVIOUS_TOKEN)

        self.assertIsNone(await verifier.verify_token("wrong-token"))

    async def test_compares_every_configured_token_for_every_request(self) -> None:
        verifier = StaticTokenVerifier(PRIMARY_TOKEN, PREVIOUS_TOKEN)

        for presented in (PRIMARY_TOKEN, PREVIOUS_TOKEN, "wrong-token"):
            with patch(
                "second_brain_mcp.auth.secrets.compare_digest",
                wraps=secrets.compare_digest,
            ) as compare_digest:
                await verifier.verify_token(presented)

            self.assertEqual(
                compare_digest.call_args_list,
                [call(presented, PRIMARY_TOKEN), call(presented, PREVIOUS_TOKEN)],
            )

    def test_rejects_empty_primary_token(self) -> None:
        with self.assertRaisesRegex(ValueError, "SECOND_BRAIN_MCP_HTTP_TOKEN is required"):
            StaticTokenVerifier("   ")

    def test_rejects_short_primary_and_present_previous_tokens(self) -> None:
        cases = (
            ("s" * 31, None, "SECOND_BRAIN_MCP_HTTP_TOKEN"),
            (PRIMARY_TOKEN, "s" * 31, "HTTP_TOKEN_PREVIOUS"),
            (PRIMARY_TOKEN, "   ", "HTTP_TOKEN_PREVIOUS"),
        )
        for primary, previous, expected in cases:
            with self.subTest(expected=expected, previous=previous):
                with self.assertRaisesRegex(ValueError, expected) as raised:
                    if previous is None:
                        StaticTokenVerifier(primary)
                    else:
                        StaticTokenVerifier(primary, previous)
                self.assertNotIn("s" * 31, str(raised.exception))

    async def test_accepts_boundary_longer_and_absent_previous_tokens(
        self,
    ) -> None:
        boundary = StaticTokenVerifier(PRIMARY_TOKEN, PREVIOUS_TOKEN)
        longer = StaticTokenVerifier(LONG_TOKEN, LONG_TOKEN)
        absent = StaticTokenVerifier(PRIMARY_TOKEN)

        self.assertIsNotNone(await boundary.verify_token(PRIMARY_TOKEN))
        self.assertIsNotNone(await boundary.verify_token(PREVIOUS_TOKEN))
        self.assertIsNotNone(await longer.verify_token(LONG_TOKEN))
        self.assertIsNotNone(await absent.verify_token(PRIMARY_TOKEN))
