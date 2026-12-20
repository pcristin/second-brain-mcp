from __future__ import annotations

import json
import unittest
from unittest.mock import MagicMock, patch

from second_brain_mcp.embeddings import OpenAIHttpClient
from second_brain_mcp.memory_capture import (
    CAPTURE_OUTCOMES,
    PAGE_TYPES,
    MEMORY_DRAFT_SCHEMA,
    STATUSES,
    CaptureRequest,
    CaptureValidationError,
    normalize_memory_draft,
)
from second_brain_mcp.memory_validation import (
    clean_content,
    clean_title,
    classify_sources,
    normalize_confidence,
    normalize_status,
    validate_enum,
)


class CaptureContractTests(unittest.TestCase):
    def normalize(
        self,
        draft: dict[str, object],
        *,
        page_type: str | None = None,
        status: str | None = None,
    ) -> dict[str, object]:
        return normalize_memory_draft(
            draft,
            page_type,
            status,
            clean_title=clean_title,
            clean_content=clean_content,
            validate_page_type=lambda value: validate_enum(value, PAGE_TYPES, "page_type"),
            normalize_status=normalize_status,
            normalize_confidence=normalize_confidence,
        )

    def test_explicit_structured_fields_override_model_suggestions(self) -> None:
        draft = {
            "title": "A durable decision",
            "page_type": "idea",
            "status": "draft",
            "confidence": "high",
            "summary": "Use SQLite.",
            "body": "SQLite remains the local derived index.",
        }

        normalized = self.normalize(draft, page_type="decision", status="active")

        self.assertEqual(normalized["page_type"], "decision")
        self.assertEqual(normalized["status"], "active")

    def test_model_fields_are_used_only_when_caller_omits_them(self) -> None:
        draft = {
            "title": "An evolving project",
            "page_type": "project",
            "status": "paused",
            "confidence": "high",
            "summary": "Pause the migration.",
            "body": "The migration is intentionally paused.",
        }

        normalized = self.normalize(draft)

        self.assertEqual(normalized["page_type"], "project")
        self.assertEqual(normalized["status"], "paused")

    def test_capture_request_defaults_do_not_claim_structured_authority(self) -> None:
        request = CaptureRequest(content="Remember this")

        self.assertIsNone(request.page_type)
        self.assertIsNone(request.status)
        self.assertEqual(request.privacy, "personal")
        self.assertEqual(request.source_paths, ())
        self.assertEqual(request.source_uris, ())

    def test_sources_are_split_validated_deduplicated_and_projected(self) -> None:
        references = classify_sources(
            source_paths=["wiki/projects/alpha.md", "wiki/projects/alpha.md"],
            source_uris=["https://example.com/report", "https://example.com/report"],
            legacy_sources=["wiki/decisions/beta.md", "https://example.org/source"],
        )

        self.assertEqual(
            references.paths,
            ("wiki/projects/alpha.md", "wiki/decisions/beta.md"),
        )
        self.assertEqual(
            references.uris,
            ("https://example.com/report", "https://example.org/source"),
        )
        self.assertTrue(references.legacy_used)
        self.assertEqual(
            references.legacy_projection(),
            [
                "wiki/projects/alpha.md",
                "wiki/decisions/beta.md",
                "https://example.com/report",
                "https://example.org/source",
            ],
        )

    def test_absolute_or_parent_source_paths_are_rejected_with_field_context(self) -> None:
        for invalid in ("/etc/passwd", "../outside.md", "wiki/../../outside.md"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(CaptureValidationError) as caught:
                    classify_sources(source_paths=[invalid])
                self.assertEqual(caught.exception.field, "source_paths")

    def test_source_uris_require_http_or_https_and_a_hostname(self) -> None:
        for invalid in ("file:///tmp/note.md", "ftp://example.com/note", "https:///missing-host"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(CaptureValidationError) as caught:
                    classify_sources(source_uris=[invalid])
                self.assertEqual(caught.exception.field, "source_uris")

    def test_capture_contract_declares_stable_outcomes_and_strict_schema(self) -> None:
        self.assertEqual(
            CAPTURE_OUTCOMES,
            {
                "created",
                "recorded_unverified",
                "appended",
                "routed_review",
                "rejected_validation",
                "dependency_failure",
                "system_failure",
            },
        )
        self.assertFalse(MEMORY_DRAFT_SCHEMA["additionalProperties"])
        self.assertEqual(MEMORY_DRAFT_SCHEMA["properties"]["page_type"]["enum"], list(PAGE_TYPES))
        self.assertEqual(MEMORY_DRAFT_SCHEMA["properties"]["status"]["enum"], sorted(STATUSES))

    @patch("second_brain_mcp.embeddings.urllib.request.urlopen")
    def test_openai_memory_draft_uses_strict_schema_and_client_timeout(self, urlopen: MagicMock) -> None:
        response = urlopen.return_value.__enter__.return_value
        response.read.return_value = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "title": "Captured decision",
                                    "page_type": "decision",
                                    "status": "active",
                                    "confidence": "high",
                                    "summary": "Use strict output.",
                                    "body": "Memory drafting uses a strict schema.",
                                    "suggested_links": [],
                                    "decision_reason": "The caller requested durable capture.",
                                    "warnings": [],
                                }
                            )
                        }
                    }
                ]
            }
        ).encode("utf-8")
        client = OpenAIHttpClient("test-key", timeout_seconds=3.5)

        client.draft_memory("Remember strict output.")

        request = urlopen.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        response_format = payload["response_format"]
        self.assertEqual(response_format["type"], "json_schema")
        self.assertTrue(response_format["json_schema"]["strict"])
        self.assertFalse(response_format["json_schema"]["schema"]["additionalProperties"])
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 3.5)


if __name__ == "__main__":
    unittest.main()
