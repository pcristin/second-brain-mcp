"""Configuration tests for the native MCP daemon."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
from pathlib import Path
import unittest

from second_brain_mcp.native_server import NativeServerSettings, create_app


PRIMARY_TOKEN = "p" * 32
PREVIOUS_TOKEN = "r" * 32
LONG_TOKEN = "l" * 48
TOKEN_ENV = {"SECOND_BRAIN_MCP_HTTP_TOKEN": PRIMARY_TOKEN}


class NativeServerSettingsTests(unittest.TestCase):
    def test_defaults_are_exact_and_settings_are_frozen(self) -> None:
        settings = NativeServerSettings.from_env(TOKEN_ENV)

        self.assertEqual(settings.root, Path.home() / ".local/share/second-brain")
        self.assertEqual(settings.host, "127.0.0.1")
        self.assertEqual(settings.port, 8765)
        self.assertEqual(settings.path, "/mcp")
        self.assertFalse(settings.write_enabled)
        self.assertFalse(settings.openai_enabled)
        self.assertEqual(settings.max_concurrency, 8)
        self.assertIsNone(settings.session_idle_timeout_seconds)
        self.assertEqual(
            settings.public_url, "http://127.0.0.1:8765"
        )
        self.assertEqual(settings.token, PRIMARY_TOKEN)
        self.assertEqual(settings.previous_token, "")
        with self.assertRaises(FrozenInstanceError):
            settings.port = 1

    def test_boolean_flags_use_only_the_explicit_true_allowlist(self) -> None:
        for value in ("1", "true", "TRUE", "yes", "YeS", "on", " ON "):
            with self.subTest(value=value):
                settings = NativeServerSettings.from_env(
                    {
                        **TOKEN_ENV,
                        "SECOND_BRAIN_MCP_ENABLE_WRITE": value,
                        "SECOND_BRAIN_MCP_ENABLE_OPENAI": value,
                    }
                )
                self.assertTrue(settings.write_enabled)
                self.assertTrue(settings.openai_enabled)

        for value in ("", "0", "false", "no", "off", "enabled", "2"):
            with self.subTest(value=value):
                settings = NativeServerSettings.from_env(
                    {
                        **TOKEN_ENV,
                        "SECOND_BRAIN_MCP_ENABLE_WRITE": value,
                        "SECOND_BRAIN_MCP_ENABLE_OPENAI": value,
                    }
                )
                self.assertFalse(settings.write_enabled)
                self.assertFalse(settings.openai_enabled)

    def test_rejects_missing_token_and_unsafe_runtime_values(self) -> None:
        invalid = (
            ({}, "SECOND_BRAIN_MCP_HTTP_TOKEN is required"),
            ({"SECOND_BRAIN_MCP_HTTP_TOKEN": "   "}, "HTTP_TOKEN is required"),
            ({**TOKEN_ENV, "SECOND_BRAIN_MCP_PORT": "0"}, "PORT"),
            ({**TOKEN_ENV, "SECOND_BRAIN_MCP_PORT": "65536"}, "PORT"),
            ({**TOKEN_ENV, "SECOND_BRAIN_MCP_PORT": "abc"}, "PORT"),
            (
                {**TOKEN_ENV, "SECOND_BRAIN_MCP_MAX_CONCURRENCY": "0"},
                "MAX_CONCURRENCY",
            ),
            (
                {**TOKEN_ENV, "SECOND_BRAIN_MCP_MAX_CONCURRENCY": "33"},
                "MAX_CONCURRENCY",
            ),
            (
                {**TOKEN_ENV, "SECOND_BRAIN_MCP_MAX_CONCURRENCY": "abc"},
                "MAX_CONCURRENCY",
            ),
            (
                {
                    **TOKEN_ENV,
                    "SECOND_BRAIN_MCP_SESSION_IDLE_TIMEOUT_SECONDS": "0",
                },
                "SESSION_IDLE_TIMEOUT_SECONDS",
            ),
            (
                {
                    **TOKEN_ENV,
                    "SECOND_BRAIN_MCP_SESSION_IDLE_TIMEOUT_SECONDS": "86401",
                },
                "SESSION_IDLE_TIMEOUT_SECONDS",
            ),
            (
                {
                    **TOKEN_ENV,
                    "SECOND_BRAIN_MCP_SESSION_IDLE_TIMEOUT_SECONDS": "nan",
                },
                "SESSION_IDLE_TIMEOUT_SECONDS",
            ),
            (
                {
                    **TOKEN_ENV,
                    "SECOND_BRAIN_MCP_SESSION_IDLE_TIMEOUT_SECONDS": "abc",
                },
                "SESSION_IDLE_TIMEOUT_SECONDS",
            ),
            ({**TOKEN_ENV, "SECOND_BRAIN_MCP_HOST": "0.0.0.0"}, "HOST"),
            ({**TOKEN_ENV, "SECOND_BRAIN_MCP_HOST": "localhost"}, "HOST"),
            ({**TOKEN_ENV, "SECOND_BRAIN_MCP_PATH": "/api/mcp"}, "PATH"),
        )
        for environ, message in invalid:
            with self.subTest(environ=environ):
                with self.assertRaisesRegex(ValueError, message):
                    NativeServerSettings.from_env(environ)

    def test_accepts_previous_rotation_token(self) -> None:
        settings = NativeServerSettings.from_env(
            {
                **TOKEN_ENV,
                "SECOND_BRAIN_MCP_HTTP_TOKEN_PREVIOUS": PREVIOUS_TOKEN,
            }
        )

        self.assertEqual(settings.previous_token, PREVIOUS_TOKEN)

    def test_rejects_short_primary_and_present_previous_tokens(self) -> None:
        cases = (
            (
                {"SECOND_BRAIN_MCP_HTTP_TOKEN": "s" * 31},
                "SECOND_BRAIN_MCP_HTTP_TOKEN",
            ),
            (
                {
                    **TOKEN_ENV,
                    "SECOND_BRAIN_MCP_HTTP_TOKEN_PREVIOUS": "s" * 31,
                },
                "HTTP_TOKEN_PREVIOUS",
            ),
            (
                {**TOKEN_ENV, "SECOND_BRAIN_MCP_HTTP_TOKEN_PREVIOUS": "   "},
                "HTTP_TOKEN_PREVIOUS",
            ),
        )
        for environ, expected in cases:
            with self.subTest(expected=expected):
                with self.assertRaisesRegex(ValueError, expected) as raised:
                    NativeServerSettings.from_env(environ)
                self.assertNotIn("s" * 31, str(raised.exception))

    def test_accepts_boundary_longer_and_absent_previous_tokens(self) -> None:
        boundary = NativeServerSettings.from_env(
            {
                "SECOND_BRAIN_MCP_HTTP_TOKEN": f" {PRIMARY_TOKEN} ",
                "SECOND_BRAIN_MCP_HTTP_TOKEN_PREVIOUS": PREVIOUS_TOKEN,
            }
        )
        longer = NativeServerSettings.from_env(
            {"SECOND_BRAIN_MCP_HTTP_TOKEN": LONG_TOKEN}
        )
        absent = NativeServerSettings.from_env(TOKEN_ENV)

        self.assertEqual(boundary.token, PRIMARY_TOKEN)
        self.assertEqual(boundary.previous_token, PREVIOUS_TOKEN)
        self.assertEqual(longer.token, LONG_TOKEN)
        self.assertEqual(absent.previous_token, "")

    def test_create_app_revalidates_manually_constructed_settings(self) -> None:
        valid = NativeServerSettings.from_env(TOKEN_ENV)
        cases = (
            replace(valid, token="s" * 31),
            replace(valid, previous_token="s" * 31),
        )
        for settings in cases:
            with self.subTest(previous=bool(settings.previous_token)):
                with self.assertRaisesRegex(ValueError, "HTTP_TOKEN") as raised:
                    create_app(settings)
                self.assertNotIn("s" * 31, str(raised.exception))

    def test_accepts_small_positive_session_timeout_for_bounded_tests(
        self,
    ) -> None:
        settings = NativeServerSettings.from_env(
            {
                **TOKEN_ENV,
                "SECOND_BRAIN_MCP_SESSION_IDLE_TIMEOUT_SECONDS": "0.1",
            }
        )

        self.assertEqual(settings.session_idle_timeout_seconds, 0.1)


if __name__ == "__main__":
    unittest.main()
