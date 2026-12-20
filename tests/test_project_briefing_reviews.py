from __future__ import annotations

import hashlib
import json

try:
    from .second_brain_test_support import *
    from .test_project_briefing import write_page
except ImportError:
    from second_brain_test_support import *
    from test_project_briefing import write_page


def review_block(title: str, action: str, project_path: str = "wiki/projects/atlas.md") -> str:
    provenance = json.dumps({"project_path": project_path}, ensure_ascii=False, sort_keys=True)
    return (
        f"## {title}\n"
        "- Status: unresolved\n"
        "- Privacy: personal\n"
        "- Context: A project decision remains.\n"
        f"  - [ ] {action}\n"
        f"- Provenance JSON: {provenance}\n\n"
    )



class ProjectBriefingReviewTests(VaultTestCase):
    def assert_citations_roundtrip(self, root, result: dict) -> None:
        citations = {item["id"]: item for item in result["citations"]}
        for section in ("current_decisions", "changes", "open_questions", "next_actions"):
            for item in result[section]:
                self.assertTrue(item["citation_ids"])
                self.assertLessEqual(set(item["citation_ids"]), set(citations))
        for citation in citations.values():
            raw = (root / citation["path"]).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), citation["content_sha256"])
            lines = raw.decode("utf-8").splitlines(keepends=True)
            excerpt = "".join(lines[citation["line_start"] - 1:citation["line_end"]])
            self.assertEqual(citation["excerpt"], excerpt)

    def test_review_queue_paginates_and_excludes_unrelated_projects(self) -> None:
        from second_brain_mcp.server import Vault

        _temp, root = self.make_root()
        write_page(root, "wiki/projects/atlas.md", title="Atlas", page_type="project", scope="atlas")
        write_page(root, "wiki/projects/borealis.md", title="Borealis", page_type="project", scope="borealis")
        reviews_dir = root / "reviews"
        reviews_dir.mkdir(parents=True)
        blocks = [
            review_block(f"Review {index:03d}", f"Unrelated action {index}", "wiki/projects/borealis.md")
            for index in range(100)
        ]
        blocks.append(review_block("Atlas launch", "Confirm Atlas launch checklist"))
        (reviews_dir / "inbox.md").write_text("# Review Inbox\n\n" + "".join(blocks), encoding="utf-8")
        (reviews_dir / "resolved.md").write_text("# Resolved\n", encoding="utf-8")

        result = Vault(root).project_briefing("atlas", as_of="2026-09-20")

        self.assertEqual(result["coverage"]["reviews_scanned"], 101)
        self.assertEqual(result["coverage"]["review_total"], 101)
        self.assertEqual(result["coverage"]["reviews_in_scope"], 1)
        self.assertEqual([item["text"] for item in result["next_actions"]], [
            "  - [ ] Confirm Atlas launch checklist",
        ])
        self.assert_citations_roundtrip(root, result)

    def test_changed_review_snapshot_retries_complete_briefing_once(self) -> None:
        from second_brain_mcp.server import Vault
        from second_brain_mcp import reviews
        from unittest.mock import patch

        _temp, root = self.make_root()
        write_page(root, "wiki/projects/atlas.md", title="Atlas", page_type="project", scope="atlas")
        first = review_block("Atlas one", "First review action")
        second = review_block("Atlas two", "Second review action")
        first_row = reviews.review_items(first, default_status="unresolved")[0]
        second_row = reviews.review_items(second, default_status="unresolved")[0]
        call = 0

        def changing_pages(self, review_id="", status="all", limit=20, include_raw=False, cursor=""):
            nonlocal call
            call += 1
            if call == 1:
                return {"status": "ok", "queue_fingerprint": "first", "total": 2,
                        "items": [first_row], "next_cursor": "next", "inbox": first + second,
                        "resolved": ""}
            if call == 2:
                return {"status": "stale_cursor", "queue_fingerprint": "changed", "total": 2,
                        "items": [], "next_cursor": "", "inbox": "", "resolved": ""}
            if call == 3:
                return {"status": "ok", "queue_fingerprint": "second", "total": 2,
                        "items": [first_row], "next_cursor": "next", "inbox": first + second,
                        "resolved": ""}
            return {"status": "ok", "queue_fingerprint": "second", "total": 2,
                    "items": [second_row], "next_cursor": "", "inbox": "", "resolved": ""}

        with patch.object(Vault, "list_reviews", changing_pages):
            result = Vault(root).project_briefing("atlas", as_of="2026-09-20")

        self.assertEqual(call, 4)
        self.assertEqual(result["coverage"]["retries"], 1)
        self.assertEqual(result["coverage"]["reviews_scanned"], 2)
        self.assertEqual(result["coverage"]["review_queue_fingerprint"], "second")
        self.assertEqual(len(result["next_actions"]), 2)

    def test_second_review_snapshot_change_returns_explicit_partial_coverage(self) -> None:
        from second_brain_mcp.server import Vault
        from second_brain_mcp import reviews
        from unittest.mock import patch

        _temp, root = self.make_root()
        write_page(root, "wiki/projects/atlas.md", title="Atlas", page_type="project", scope="atlas")
        row = reviews.review_items(review_block("Atlas partial", "Keep this first-page action"), default_status="unresolved")[0]
        call = 0

        def repeatedly_changing_pages(self, review_id="", status="all", limit=20, include_raw=False, cursor=""):
            nonlocal call
            call += 1
            fingerprint = "first" if call < 3 else "second"
            if call in {2, 4}:
                return {"status": "stale_cursor", "queue_fingerprint": fingerprint + "-changed", "total": 2,
                        "items": [], "next_cursor": "", "inbox": "", "resolved": ""}
            return {"status": "ok", "queue_fingerprint": fingerprint, "total": 2,
                    "items": [row], "next_cursor": "next", "inbox": review_block("Atlas partial", "Keep this first-page action"),
                    "resolved": ""}

        with patch.object(Vault, "list_reviews", repeatedly_changing_pages):
            result = Vault(root).project_briefing("atlas", as_of="2026-09-20")

        self.assertEqual(call, 4)
        self.assertIn("review_snapshot_changed_twice", result["warnings"])
        self.assertIn("review_coverage_partial", result["warnings"])
        self.assertTrue(result["coverage"]["truncated"])
        self.assertEqual(result["coverage"]["retries"], 1)
        self.assertEqual(len(result["next_actions"]), 1)

    def test_review_cursor_loop_is_bounded_and_reported_as_truncated(self) -> None:
        from second_brain_mcp.server import Vault
        from unittest.mock import patch

        _temp, root = self.make_root()
        write_page(root, "wiki/projects/atlas.md", title="Atlas", page_type="project", scope="atlas")
        calls = 0

        def repeating_cursor(self, review_id="", status="all", limit=20, include_raw=False, cursor=""):
            nonlocal calls
            calls += 1
            return {"status": "ok", "queue_fingerprint": "stable", "total": 1,
                    "items": [], "next_cursor": "same", "inbox": "", "resolved": ""}

        with patch.object(Vault, "list_reviews", repeating_cursor), patch(
            "second_brain_mcp.vault_briefing.MAX_REVIEW_PAGES", 3
        ):
            result = Vault(root).project_briefing("atlas", as_of="2026-09-20")

        self.assertEqual(calls, 3)
        self.assertTrue(result["coverage"]["truncated"])
        self.assertIn("review_scan_truncated", result["warnings"])
