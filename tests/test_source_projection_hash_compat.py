from __future__ import annotations

import hashlib
import unittest

from second_brain_mcp.source_connections import parse_raw_source


def _raw_projection(body: str, stored_hash: str) -> bytes:
    text = (
        "---\n"
        "title: Retained Legacy Article\n"
        "type: raw-source\n"
        "privacy: personal\n"
        "source_type: web\n"
        "source_uri: https://example.invalid/article\n"
        f"content_hash: {stored_hash}\n"
        "---\n\n"
        "# Retained Legacy Article\n\n"
        f"{body}"
    )
    return text.encode("utf-8")


class SourceProjectionHashCompatibilityTests(unittest.TestCase):
    def test_accepts_exact_legacy_body_hash_including_final_newline(self) -> None:
        body = "Retained café article body.\n"
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        raw = _raw_projection(body, f"sha256:{digest}")
        document = raw.decode("utf-8")

        parsed = parse_raw_source("raw/sources/article.md", "raw/sources/article.md", raw)

        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.content, body)
        self.assertEqual(parsed.content_sha256, digest)
        self.assertEqual(parsed.document_sha256, hashlib.sha256(raw).hexdigest())
        self.assertEqual(parsed.content_offset, document.index(body))
        self.assertEqual(parsed.metadata["privacy"], "personal")

    def test_accepts_current_projection_hash_without_final_newline(self) -> None:
        body_without_final_newline = "Current retained article body."
        projected_tail = body_without_final_newline + "\n"
        digest = hashlib.sha256(body_without_final_newline.encode("utf-8")).hexdigest()
        raw = _raw_projection(projected_tail, digest)

        parsed = parse_raw_source("raw/sources/current.md", "raw/sources/current.md", raw)

        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.content, body_without_final_newline)
        self.assertEqual(parsed.content_sha256, digest)

    def test_rejects_projection_when_stored_hash_matches_neither_exact_body(self) -> None:
        raw = _raw_projection("Untampered body.\n", "sha256:" + "0" * 64)

        parsed = parse_raw_source("raw/sources/tampered.md", "raw/sources/tampered.md", raw)

        self.assertIsNone(parsed)


if __name__ == "__main__":
    unittest.main()
