from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from second_brain_mcp.tool_executor import ToolExecutionResult
from second_brain_mcp.vault import Vault


class MemoryGardenerBoundsTests(unittest.TestCase):
    def test_private_review_and_canonical_pages_never_enter_proposals(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "wiki" / "decisions").mkdir(parents=True)
            (root / "wiki" / "concepts").mkdir(parents=True)
            (root / "reviews").mkdir()
            review_ids = (
                "00000000000000a1",
                "00000000000000a2",
                "00000000000000a3",
            )
            inbox = ["# Review Inbox\n\n"]
            for index, (privacy, review_id) in enumerate(
                zip(("private", "sensitive", "personal"), review_ids, strict=True)
            ):
                block = (
                    f"## [2026-07-0{index + 1}T00:00:00Z] Review {index}\n\n"
                    f"- Review ID: {review_id}\n- Status: unresolved\n"
                    f"- Privacy: {privacy}\n- Context: REVIEW_{privacy.upper()}_CANARY\n\n"
                )
                inbox.append(block.replace("\n", "\r\n") if privacy == "personal" else block)
            (root / "reviews" / "inbox.md").write_text("".join(inbox), encoding="utf-8")
            (root / "wiki" / "decisions" / "resolutions.md").write_text(
                "---\ntype: decision\nscope: atlas\nstatus: active\n"
                "trust_zone: canonical\nresolves_reviews: ["
                + ", ".join(review_ids)
                + "]\n---\nAn explicit resolution.\n",
                encoding="utf-8",
            )
            for privacy in ("private", "sensitive"):
                for suffix in ("a", "b"):
                    (root / "wiki" / "concepts" / f"{privacy}-{suffix}.md").write_text(
                        "---\ntype: concept\nscope: atlas\nstatus: active\n"
                        f"privacy: {privacy}\ntrust_zone: canonical\n---\n\n"
                        f"CANONICAL_{privacy.upper()}_CANARY\n",
                        encoding="utf-8",
                    )

            result = Vault(root).garden_memory(scope="atlas")

        serialized = json.dumps(result, ensure_ascii=False)
        self.assertEqual(len(result["proposals"]), 1)
        self.assertIn(
            "- Status: resolved\r\n- Privacy: personal",
            result["proposals"][0]["after"]["reviews/inbox.md"],
        )
        for canary in (
            "REVIEW_PRIVATE_CANARY",
            "REVIEW_SENSITIVE_CANARY",
            "CANONICAL_PRIVATE_CANARY",
            "CANONICAL_SENSITIVE_CANARY",
        ):
            self.assertNotIn(canary, serialized)

    def test_truncated_wiki_scan_does_not_return_partial_duplicate_group(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wiki = root / "wiki" / "concepts"
            wiki.mkdir(parents=True)
            for index in range(3):
                (wiki / f"duplicate-{index}.md").write_text(
                    "---\ntype: concept\nscope: atlas\nstatus: active\n"
                    "trust_zone: canonical\n---\n\nA shared fact.\n",
                    encoding="utf-8",
                )

            with patch("second_brain_mcp.vault_gardener.MAX_GARDEN_DOCUMENTS", 2):
                result = Vault(root).garden_memory(scope="atlas")

        self.assertIn("document_scan_truncated", result["warnings"])
        self.assertEqual(result["proposals"], [])
        self.assertEqual(result["total_candidates"], 0)

    def test_conflicting_authority_contradiction_and_supersession_exclude_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wiki = root / "wiki" / "concepts"
            wiki.mkdir(parents=True)
            metadata_pairs = (
                ("authority", "human", "inferred"),
                ("contradicts", "wiki/decisions/a.md", "wiki/decisions/b.md"),
                ("supersedes", "wiki/decisions/old-a.md", "wiki/decisions/old-b.md"),
            )
            for index, (field, left, right) in enumerate(metadata_pairs):
                for suffix, value in (("a", left), ("b", right)):
                    (wiki / f"{field}-{suffix}.md").write_text(
                        "---\ntype: concept\nscope: atlas\nstatus: active\n"
                        f"{field}: {value}\ntrust_zone: canonical\n---\n\n"
                        f"Shared wording for conflict {index}.\n",
                        encoding="utf-8",
                    )

            result = Vault(root).garden_memory(scope="atlas")

        self.assertFalse(
            any(item["kind"] == "consolidate" for item in result["proposals"])
        )

    def test_paged_response_bounds_duplicated_escaped_mcp_envelope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            vault = Vault(Path(directory))
            snapshot = {
                "source_generation": "generation-1",
                "pages": [],
                "all_page_paths": set(),
                "documents_truncated": False,
                "queue_items": [],
                "inbox_bytes": b"",
                "resolved_bytes": b"",
                "inbox_exists": False,
                "resolved_exists": False,
                "queue_fingerprint": "a" * 64,
                "reviews_truncated": False,
                "scanned": {"documents": 3500, "reviews": 5, "review_pages": 1},
                "warnings": [],
            }
            proposals = []
            before_text = 'café "quoted" \\ path\n' * 1050
            after_text = 'café "resolved" \\ path\n' * 1050
            for proposal_index in range(5):
                target = f"wiki/decisions/target-{proposal_index}.md"
                evidence = [
                    {
                        "role": "explicit_review_relation",
                        "path": f"wiki/decisions/source-{index:04d}.md",
                        "content_sha256": "a" * 64,
                        "line_start": 6,
                        "line_end": 6,
                        "excerpt": 'Resolved review: 0123456789abcdef — café "exact" \\ path',
                        "excerpt_sha256": "b" * 64,
                        "review_id": "0123456789abcdef",
                    }
                    for index in range(703)
                ]
                proposals.append(
                    {
                        "proposal_id": f"{proposal_index:064x}",
                        "payload_hash": "c" * 64,
                        "kind": "resolve_review",
                        "targets": [target],
                        "expected_hashes": {target: "d" * 64},
                        "evidence": evidence,
                        "reason": "Explicit evidence supports this proposal.",
                        "confidence": "high",
                        "before": {target: before_text},
                        "after": {target: after_text},
                        "preview_mode": "full_files",
                        "preview_anchors": {},
                    }
                )
            unpaged = {
                "proposals": proposals,
                "scanned": snapshot["scanned"],
                "total_candidates": len(proposals),
                "next_cursor": "",
                "snapshot_hash": "e" * 64,
                "warnings": [],
            }
            unpaged_text = json.dumps(unpaged, ensure_ascii=False)
            unpaged_wire = ToolExecutionResult(
                [{"type": "text", "text": unpaged_text}], unpaged, False
            ).to_wire()
            with patch.object(Vault, "_garden_snapshot", return_value=snapshot), patch(
                "second_brain_mcp.vault_gardener.build_proposals",
                return_value=(proposals, False),
            ):
                response_pages = [vault.garden_memory(scope="atlas", limit=5)]
                while response_pages[-1]["next_cursor"]:
                    response_pages.append(
                        vault.garden_memory(
                            scope="atlas",
                            limit=5,
                            cursor=response_pages[-1]["next_cursor"],
                        )
                    )

        self.assertGreater(
            len(json.dumps(unpaged_wire, ensure_ascii=True).encode("ascii")),
            1024 * 1024,
        )
        returned_ids = []
        response_page_reduced = False
        for page in response_pages:
            actual_text = json.dumps(page, ensure_ascii=False)
            actual_wire = ToolExecutionResult(
                [{"type": "text", "text": actual_text}], page, False
            ).to_wire()
            actual_bytes = len(
                json.dumps(actual_wire, ensure_ascii=True).encode("ascii")
            )
            self.assertLessEqual(actual_bytes + 64 * 1024, 1024 * 1024)
            self.assertTrue(all(len(item["evidence"]) == 703 for item in page["proposals"]))
            returned_ids.extend(item["proposal_id"] for item in page["proposals"])
            response_page_reduced |= "response_page_reduced" in page["warnings"]
        self.assertEqual(returned_ids, [f"{index:064x}" for index in range(5)])
        self.assertTrue(response_page_reduced)


if __name__ == "__main__":
    unittest.main()
