from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from second_brain_mcp.gardening_renderers import (
    _resolution_relations,
    render_review_resolution,
    review_records,
    sha256_bytes,
)
from second_brain_mcp.vault import Vault


class MemoryGardenerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        (self.root / "wiki").mkdir()
        (self.root / "reviews").mkdir()
        self.vault = Vault(self.root)

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def _page(
        self,
        path: str,
        *,
        page_type: str = "concept",
        scope: str = "atlas",
        status: str = "active",
        body: str = "A durable fact.",
        extra: str = "",
        trust_zone: str = "canonical",
    ) -> str:
        metadata = (
            "---\n"
            f"type: {page_type}\n"
            f"scope: {scope}\n"
            f"status: {status}\n"
            f"trust_zone: {trust_zone}\n"
            f"{extra}"
            "---\n"
        )
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(metadata + body.rstrip("\n") + "\n", encoding="utf-8")
        return path

    def _review(self, review_id: str, index: int, title: str = "Queued item") -> str:
        return (
            f"## [2026-07-{(index % 28) + 1:02d}T00:00:00Z] {title} {index}\n\n"
            f"- Review ID: {review_id}\n"
            "- Status: unresolved\n"
            "- Context: Needs a human decision.\n\n"
        )

    def _tree_bytes(self) -> dict[str, bytes]:
        return {
            path.relative_to(self.root).as_posix(): path.read_bytes()
            for path in sorted(self.root.rglob("*"))
            if path.is_file()
        }

    def test_finds_exact_resolution_beyond_first_queue_page_and_ignores_age(self) -> None:
        review_ids = [f"{index:016x}" for index in range(205)]
        inbox = "# Review Inbox\n\n" + "".join(
            self._review(review_id, index, "July review")
            for index, review_id in enumerate(review_ids)
        )
        (self.root / "reviews" / "inbox.md").write_text(inbox, encoding="utf-8")
        (self.root / "reviews" / "resolved.md").write_text(
            "# Resolved Reviews\n", encoding="utf-8"
        )
        target_id = review_ids[-1]
        self._page(
            "wiki/decisions/resolve-atlas-review.md",
            page_type="decision",
            extra=f'resolves_reviews:\n  - "{target_id}"\n',
            body="The exact queued item is resolved by this canonical decision.\n",
        )

        result = self.vault.garden_memory(scope="atlas", limit=5)

        self.assertEqual(result["scanned"]["reviews"], 205)
        self.assertEqual(len(result["proposals"]), 1)
        proposal = result["proposals"][0]
        self.assertEqual(proposal["kind"], "resolve_review")
        self.assertEqual(proposal["evidence"][0]["review_id"], target_id)
        self.assertTrue(
            any(
                evidence["path"] == "wiki/decisions/resolve-atlas-review.md"
                for evidence in proposal["evidence"]
            )
        )
        self.assertNotIn("Resolved at:", proposal["after"]["reviews/inbox.md"])
        self.assertEqual(proposal["preview_mode"], "review_segments")
        self.assertIn("reviews/resolved.md", proposal["targets"])

    def test_review_resolution_requires_canonical_source_scope_to_match_queue_scope(self) -> None:
        review_id = "00000000000000aa"
        review = self._review(review_id, 1).replace(
            "- Context:", '- Provenance JSON: {"scope":"atlas"}\n- Context:'
        )
        (self.root / "reviews" / "inbox.md").write_text(
            "# Review Inbox\n\n" + review, encoding="utf-8"
        )
        self._page(
            "wiki/decisions/matching-scope.md",
            page_type="decision",
            scope="atlas",
            extra=f"resolves_reviews:\n  - {review_id}\n",
        )
        self._page(
            "wiki/decisions/mismatched-scope.md",
            page_type="decision",
            scope="borealis",
            extra=f"resolves_reviews:\n  - {review_id}\n",
        )

        result = self.vault.garden_memory()

        self.assertEqual(len(result["proposals"]), 1)
        evidence_paths = {
            item["path"] for item in result["proposals"][0]["evidence"]
        }
        self.assertIn("wiki/decisions/matching-scope.md", evidence_paths)
        self.assertNotIn("wiki/decisions/mismatched-scope.md", evidence_paths)

    def test_age_or_similar_titles_do_not_resolve_reviews(self) -> None:
        old_id = "00000000000000a1"
        inbox = "# Review Inbox\n\n" + self._review(old_id, 0, "Old unresolved topic")
        (self.root / "reviews" / "inbox.md").write_text(inbox, encoding="utf-8")
        self._page(
            "wiki/decisions/unrelated.md",
            page_type="decision",
            body=(
                f"This page mentions the old unresolved topic and {old_id}, "
                "but does not resolve it.\n"
            ),
        )

        result = self.vault.garden_memory(scope="atlas")

        self.assertEqual(result["proposals"], [])
        self.assertEqual(result["total_candidates"], 0)

    def test_exact_duplicate_body_requires_same_nonempty_scope_and_excludes_protected(self) -> None:
        body = "\nA durable fact with exact wording.\n\n"
        same_title = "title: Same title, different scopes\n"
        first = self._page("wiki/concepts/first.md", body=body, extra=same_title)
        second = self._page(
            "wiki/concepts/second.md",
            body="A durable fact with exact wording.\n",
            extra=same_title,
        )
        self._page(
            "wiki/concepts/different-scope.md",
            scope="borealis",
            body="A durable fact with exact wording.\n",
            extra=same_title,
        )
        self._page(
            "wiki/goals/protected-first.md",
            page_type="goal",
            body="Protected durable wording.\n",
            trust_zone="protected",
        )
        self._page(
            "wiki/goals/protected-second.md",
            page_type="goal",
            body="Protected durable wording.\n",
            trust_zone="protected",
        )

        result = self.vault.garden_memory(scope="atlas")

        proposals = [item for item in result["proposals"] if item["kind"] == "consolidate"]
        self.assertEqual(len(proposals), 1)
        proposal = proposals[0]
        self.assertIn(first, proposal["targets"])
        self.assertIn(second, proposal["targets"])
        self.assertNotIn("wiki/concepts/different-scope.md", proposal["targets"])
        self.assertNotIn("wiki/goals/protected-first.md", proposal["targets"])
        self.assertNotIn("wiki/goals/protected-second.md", proposal["targets"])
        self.assertTrue(
            any(
                path.startswith("wiki/concepts/consolidated-")
                for path in proposal["targets"]
            )
        )

    def test_duplicate_normalization_handles_crlf_without_changing_body_bytes(self) -> None:
        first_path = self.root / "wiki" / "concepts" / "crlf.md"
        first_path.parent.mkdir(parents=True, exist_ok=True)
        first = (
            "---\ntype: concept\nscope: atlas\nstatus: active\n"
            "trust_zone: canonical\n---\n\nA stable fact.\n"
        ).replace("\n", "\r\n")
        first_path.write_bytes(first.encode("utf-8"))
        second = self._page(
            "wiki/concepts/lf.md",
            body="A stable fact.\n",
        )

        result = self.vault.garden_memory(scope="atlas")

        proposal = next(item for item in result["proposals"] if item["kind"] == "consolidate")
        self.assertIn("wiki/concepts/crlf.md", proposal["targets"])
        self.assertIn("wiki/concepts/lf.md", proposal["targets"])
        self.assertIn("A stable fact.\r\n", proposal["after"]["wiki/concepts/crlf.md"])

    def test_archive_requires_explicit_done_status_and_preserves_original_content(self) -> None:
        done = self._page(
            "wiki/projects/finished.md",
            page_type="project",
            status="done",
            body="Completed implementation evidence remains here.\n",
        )
        active = self._page(
            "wiki/projects/mentions-done.md",
            page_type="project",
            status="active",
            body="This paragraph says the project is done.\n",
        )

        result = self.vault.garden_memory(scope="atlas")

        proposals = [item for item in result["proposals"] if item["kind"] == "archive_completed"]
        self.assertEqual(len(proposals), 1)
        proposal = proposals[0]
        self.assertEqual(proposal["targets"], [done])
        self.assertIn("status: archived", proposal["after"][done])
        self.assertIn("Completed implementation evidence remains here.", proposal["after"][done])
        self.assertNotIn(active, proposal["targets"])

    def test_proposal_ids_and_previews_are_deterministic_and_read_only(self) -> None:
        review_id = "00000000000000fe"
        (self.root / "reviews" / "inbox.md").write_text(
            "# Review Inbox\n\n" + self._review(review_id, 1), encoding="utf-8"
        )
        self._page(
            "wiki/decisions/resolution.md",
            page_type="decision",
            extra=f"resolves_reviews:\n  - {review_id}\n",
        )
        with self.vault._wiki_source_read_lock():
            with self.vault._mutation_lock():
                pass
        before = self._tree_bytes()

        first = self.vault.garden_memory(scope="atlas", limit=5)
        second = self.vault.garden_memory(scope="atlas", limit=5)

        self.assertEqual(first["proposals"], second["proposals"])
        self.assertEqual(first["snapshot_hash"], second["snapshot_hash"])
        self.assertEqual(before, self._tree_bytes())
        self.assertRegex(first["snapshot_hash"], r"^[0-9a-f]{64}$")
        self.assertRegex(first["proposals"][0]["proposal_id"], r"^[0-9a-f]{64}$")

    def test_review_renderer_preserves_unrelated_queue_bytes(self) -> None:
        target_id = "00000000000000e1"
        other_id = "00000000000000e2"
        target = self._review(target_id, 1, "Target")
        unrelated = self._review(other_id, 2, "Untouched")
        inbox = "# Review Inbox\n\n" + target + unrelated
        resolved = "# Resolved Reviews\n\n## Existing history\n\n- Review ID: 00000000000000ef\n"
        relation_page = (
            "---\ntype: decision\nscope: atlas\nstatus: active\ntrust_zone: canonical\n---\n"
            f"Resolved review: {target_id}\n"
        )
        inbox_hash = sha256_bytes(inbox.encode("utf-8"))
        relation_hash = sha256_bytes(relation_page.encode("utf-8"))
        target_record = review_records(inbox, "reviews/inbox.md", inbox_hash)[0]
        relation = _resolution_relations(
            "wiki/decisions/evidence.md", relation_page, relation_hash
        )

        rendered = render_review_resolution(
            inbox,
            resolved,
            target_record,
            relation,
            resolved_exists=True,
        )

        self.assertEqual(rendered["before"]["reviews/inbox.md"], target)
        self.assertIn("- Status: resolved", rendered["after"]["reviews/inbox.md"])
        self.assertTrue(rendered["full_files"]["reviews/inbox.md"].endswith(unrelated))
        self.assertTrue(rendered["full_files"]["reviews/resolved.md"].startswith(resolved))
        self.assertIn(other_id, rendered["full_files"]["reviews/inbox.md"])
        self.assertIn(target_id, rendered["full_files"]["reviews/resolved.md"])
        self.assertTrue(rendered["anchors"]["reviews/resolved.md"]["append"])

        empty_history = render_review_resolution(
            inbox, "", target_record, relation, resolved_exists=True
        )
        self.assertFalse(empty_history["anchors"]["reviews/resolved.md"]["append"])
        self.assertTrue(empty_history["after"]["reviews/resolved.md"].startswith("# Resolved"))

    def test_review_resolution_pages_are_nonoverlapping_and_snapshot_bound(self) -> None:
        first_id, second_id = "00000000000000d1", "00000000000000d2"
        inbox = "# Review Inbox\n\n" + self._review(first_id, 1, "Same date")
        inbox += self._review(second_id, 1, "Same date")
        (self.root / "reviews" / "inbox.md").write_text(inbox, encoding="utf-8")
        self._page(
            "wiki/decisions/explicit-resolutions.md",
            page_type="decision",
            extra=f"resolves_reviews:\n  - {first_id}\n  - {second_id}\n",
        )

        first = self.vault.garden_memory(scope="atlas", limit=5)

        self.assertEqual(first["total_candidates"], 2)
        self.assertEqual(len(first["proposals"]), 1)
        self.assertIn("overlapping_targets_deferred", first["warnings"])
        self.assertTrue(first["next_cursor"])
        self.assertEqual(first["proposals"][0]["preview_mode"], "review_segments")
        self.assertEqual(
            first["proposals"][0]["expected_hashes"]["reviews/inbox.md"],
            sha256_bytes(inbox.encode("utf-8")),
        )

        second = self.vault.garden_memory(
            scope="atlas", limit=5, cursor=first["next_cursor"]
        )

        self.assertEqual(second["snapshot_hash"], first["snapshot_hash"])
        self.assertEqual(len(second["proposals"]), 1)
        self.assertNotEqual(
            first["proposals"][0]["proposal_id"],
            second["proposals"][0]["proposal_id"],
        )
        (self.root / "wiki" / "decisions" / "explicit-resolutions.md").write_text(
            "changed canonical evidence\n", encoding="utf-8"
        )
        stale = self.vault.garden_memory(
            scope="atlas", limit=5, cursor=first["next_cursor"]
        )
        self.assertIn("stale_cursor", stale["warnings"])
        self.assertEqual(stale["proposals"], [])

    def test_equal_evidence_dates_have_deterministic_id_tiebreak_and_pagination(self) -> None:
        for index in range(6):
            self._page(
                f"wiki/projects/finished-{index}.md",
                page_type="project",
                status="done",
                extra="completed_at: 2026-07-01\n",
                body=f"Completed project {index}.\n",
            )

        first = self.vault.garden_memory(scope="atlas", limit=2)
        second = self.vault.garden_memory(scope="atlas", limit=2, cursor=first["next_cursor"])

        ids = [item["proposal_id"] for item in first["proposals"] + second["proposals"]]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(first["snapshot_hash"], second["snapshot_hash"])
        self.assertEqual(len(first["proposals"]), 2)
        self.assertEqual(len(second["proposals"]), 2)

    def test_two_unstable_queue_scans_return_warning_without_partial_tail(self) -> None:
        review_ids = [f"{index:016x}" for index in range(205)]
        inbox_path = self.root / "reviews" / "inbox.md"
        inbox_path.write_text(
            "# Review Inbox\n\n" + "".join(
                self._review(review_id, index)
                for index, review_id in enumerate(review_ids)
            ),
            encoding="utf-8",
        )
        target_id = review_ids[-1]
        self._page(
            "wiki/decisions/retry-evidence.md",
            page_type="decision",
            extra=f"resolves_reviews:\n  - {target_id}\n",
        )
        original = Vault.list_reviews
        mutations = 0

        def keep_changing(vault, *args, **kwargs):
            nonlocal mutations
            result = original(vault, *args, **kwargs)
            if not kwargs.get("cursor"):
                mutations += 1
                with inbox_path.open("a", encoding="utf-8") as handle:
                    handle.write(f"\n# queue change {mutations}\n")
            return result

        with patch.object(Vault, "list_reviews", new=keep_changing):
            result = self.vault.garden_memory(scope="atlas", limit=5)

        self.assertEqual(mutations, 2)
        self.assertIn("snapshot_changed_twice", result["warnings"])
        self.assertIn("restart_snapshot", result["warnings"])
        self.assertEqual(result["proposals"], [])
        self.assertEqual(result["next_cursor"], "")

    def test_conflicting_validity_metadata_disqualifies_duplicate_group(self) -> None:
        self._page(
            "wiki/concepts/window-a.md",
            body="One durable fact.\n",
            extra="valid_from: 2026-01-01\nvalid_until: 2026-10-01\n",
        )
        self._page(
            "wiki/concepts/window-b.md",
            body="One durable fact.\n",
            extra="valid_from: 2026-01-01\nvalid_until: 2026-11-01\n",
        )
        self._page(
            "wiki/concepts/shared-title-other-scope.md",
            scope="borealis",
            body="One durable fact.\n",
            extra="title: Shared title\n",
        )

        result = self.vault.garden_memory(scope="atlas")

        self.assertFalse(
            any(
                item["kind"] == "consolidate"
                and (
                    {"wiki/concepts/window-a.md", "wiki/concepts/window-b.md"}
                    <= set(item["targets"])
                )
                for item in result["proposals"]
            )
        )

    def test_changed_queue_retries_whole_snapshot_once(self) -> None:
        review_ids = [f"{index:016x}" for index in range(205)]
        inbox_path = self.root / "reviews" / "inbox.md"
        inbox_path.write_text(
            "# Review Inbox\n\n" + "".join(
                self._review(review_id, index)
                for index, review_id in enumerate(review_ids)
            ),
            encoding="utf-8",
        )
        target_id = review_ids[-1]
        self._page(
            "wiki/decisions/retry-evidence.md",
            page_type="decision",
            extra=f"resolves_reviews:\n  - {target_id}\n",
        )
        original = Vault.list_reviews
        changed = False

        def change_after_first_page(vault, *args, **kwargs):
            nonlocal changed
            result = original(vault, *args, **kwargs)
            if not changed and not kwargs.get("cursor"):
                changed = True
                with inbox_path.open("a", encoding="utf-8") as handle:
                    handle.write(self._review("0000000000000fff", 206, "Added during scan"))
            return result

        with patch.object(Vault, "list_reviews", new=change_after_first_page):
            result = self.vault.garden_memory(scope="atlas", limit=5)

        self.assertTrue(changed)
        self.assertIn("snapshot_retried", result["warnings"])
        self.assertEqual(result["scanned"]["reviews"], 206)
        self.assertEqual(len(result["proposals"]), 1)
        self.assertEqual(result["proposals"][0]["evidence"][0]["review_id"], target_id)


if __name__ == "__main__":
    unittest.main()
