from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from second_brain_mcp.memory_gardener import build_proposals
from second_brain_mcp.memory_operations import recover_operations
from second_brain_mcp.vault import Vault


class GardeningActionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "vault"
        (self.root / "wiki").mkdir(parents=True)
        (self.root / "reviews").mkdir()
        (self.root / "reviews" / "inbox.md").write_text(
            "# Review Inbox\n\n", encoding="utf-8"
        )
        self.git("init", "-q", "--initial-branch=main")
        self.git("config", "user.name", "Gardening Test")
        self.git("config", "user.email", "gardening-test@example.invalid")
        self.commit_fixture("seed")
        self.vault = Vault(self.root, write_enabled=True, openai_enabled=False)

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=self.root,
            check=True,
            text=True,
            capture_output=True,
        )
        return result.stdout.strip()

    def commit_fixture(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def add_review(self, review_id: str, title: str) -> str:
        inbox = self.root / "reviews" / "inbox.md"
        block = (
            f"## [2026-09-24T00:00:00Z] {title}\n\n"
            f"- Review ID: {review_id}\n"
            "- Status: unresolved\n"
            "- Privacy: personal\n"
            "- Context: A human decision is needed.\n\n"
        )
        with inbox.open("a", encoding="utf-8") as handle:
            handle.write(block)
        return block

    def add_resolution_source(self, review_id: str, name: str) -> str:
        relative = f"wiki/decisions/{name}.md"
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "---\ntype: decision\ntitle: Resolution source\nscope: atlas\n"
            "status: active\ntrust_zone: canonical\nresolves_reviews:\n"
            f"  - {review_id}\n---\n\nThe review has been resolved.\n",
            encoding="utf-8",
        )
        return relative

    def add_archive_page(self, name: str) -> tuple[str, bytes]:
        relative = f"wiki/ideas/{name}.md"
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = (
            f"---\ntype: idea\ntitle: {name}\nscope: atlas\n"
            "status: done\ntrust_zone: canonical\n---\n\n"
            f"Completed detail for {name}.\n"
        ).encode("utf-8")
        target.write_bytes(raw)
        return relative, raw

    def add_duplicate_pages(self) -> tuple[str, bytes, str, bytes]:
        paths = []
        bodies = []
        for name in ("duplicate-a", "duplicate-b"):
            relative = f"wiki/concepts/{name}.md"
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            raw = (
                f"---\ntype: concept\ntitle: {name}\nscope: atlas\n"
                "status: active\ntrust_zone: canonical\n---\n\n"
                "A repeated canonical fact.\n"
            ).encode("utf-8")
            target.write_bytes(raw)
            paths.append(relative)
            bodies.append(raw)
        return paths[0], bodies[0], paths[1], bodies[1]

    def previews(self, limit: int = 5) -> list[dict]:
        return self.vault.garden_memory(limit=limit)["proposals"]

    def current_candidates(self) -> list[dict]:
        snapshot = self.vault._garden_snapshot("")
        proposals, _ = build_proposals(
            scope="",
            pages=snapshot["pages"],
            queue_items=snapshot["queue_items"],
            inbox_bytes=snapshot["inbox_bytes"],
            resolved_bytes=snapshot["resolved_bytes"],
            inbox_exists=snapshot["inbox_exists"],
            resolved_exists=snapshot["resolved_exists"],
            all_page_paths=snapshot["all_page_paths"],
        )
        return proposals

    def test_forged_preview_after_is_rejected_without_canonical_write(self) -> None:
        self.add_review("0000000000000001", "One decision")
        self.add_resolution_source("0000000000000001", "resolve-one")
        self.commit_fixture("review and evidence")
        proposal = self.previews()[0]
        forged = {**proposal, "after": "unauthorized replacement"}
        inbox_before = (self.root / "reviews" / "inbox.md").read_bytes()
        head_before = self.git("rev-parse", "HEAD")

        result = self.vault.apply_gardening(
            proposals=[forged], operation_id="garden-forged"
        )

        self.assertEqual(result["items"][0]["outcome"], "conflict")
        self.assertEqual((self.root / "reviews" / "inbox.md").read_bytes(), inbox_before)
        self.assertEqual(self.git("rev-parse", "HEAD"), head_before)
        self.assertFalse((self.root / "raw" / "memory-operations").exists())

    def test_changed_evidence_conflicts_before_resolving_review(self) -> None:
        self.add_review("0000000000000002", "Evidence decision")
        source = self.add_resolution_source("0000000000000002", "resolve-evidence")
        self.commit_fixture("review and evidence")
        proposal = self.previews()[0]
        target = self.root / source
        target.write_text(
            target.read_text(encoding="utf-8").replace(
                "The review has been resolved.", "The evidence changed."
            ),
            encoding="utf-8",
        )
        self.commit_fixture("change evidence after preview")
        inbox_before = (self.root / "reviews" / "inbox.md").read_bytes()

        result = self.vault.apply_gardening(
            proposals=[proposal], operation_id="garden-stale-evidence"
        )

        self.assertEqual(result["items"][0]["outcome"], "conflict")
        self.assertEqual((self.root / "reviews" / "inbox.md").read_bytes(), inbox_before)

    def test_scoped_review_preview_regenerates_with_its_evidence_scope(self) -> None:
        review_id = "0000000000000011"
        self.add_review(review_id, "Scoped evidence decision")
        self.add_resolution_source(review_id, "resolve-atlas")
        other = self.root / "wiki" / "decisions" / "resolve-zenith.md"
        other.write_text(
            "---\ntype: decision\ntitle: Other scope\nscope: zenith\n"
            "status: active\ntrust_zone: canonical\nresolves_reviews:\n"
            f"  - {review_id}\n---\n\nOther-scope resolution.\n",
            encoding="utf-8",
        )
        self.commit_fixture("scoped review evidence")
        proposal = self.vault.garden_memory(scope="atlas")["proposals"][0]

        result = self.vault.apply_gardening(
            proposals=[proposal], operation_id="garden-scoped-review"
        )

        self.assertEqual(result["items"][0]["outcome"], "applied")
        self.assertEqual(
            [item["path"] for item in proposal["evidence"] if item["role"] == "explicit_review_relation"],
            ["wiki/decisions/resolve-atlas.md"],
        )

    def test_concurrent_evidence_operation_precedes_regeneration_under_shared_lock(self) -> None:
        self.add_review("0000000000000008", "Concurrent evidence decision")
        source = self.add_resolution_source("0000000000000008", "resolve-concurrent")
        self.commit_fixture("review and evidence")
        proposal = self.previews()[0]
        source_path = self.root / source
        source_before = source_path.read_bytes()
        source_after = source_before.replace(b"review has been resolved", b"review decision changed")
        entered = threading.Event()
        release = threading.Event()
        gardening_started = threading.Event()
        outcomes: dict[str, object] = {}

        def hold_after_prepare(point: str) -> None:
            if point == "after_prepared" and threading.current_thread().name == "evidence-writer":
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("test did not release evidence writer")

        def write_evidence() -> None:
            from second_brain_mcp.memory_operations import FileChange, apply_operation

            outcomes["writer"] = apply_operation(
                self.root,
                operation_id="evidence-change",
                kind="update",
                changes=[
                    FileChange(source, hashlib.sha256(source_before).hexdigest(), source_after)
                ],
                metadata={"reason": "concurrency fixture"},
            )

        def apply_preview() -> None:
            gardening_started.set()
            outcomes["garden"] = self.vault.apply_gardening(
                proposals=[proposal], operation_id="garden-concurrent"
            )

        with patch("second_brain_mcp.memory_operations._fault_point", side_effect=hold_after_prepare):
            writer = threading.Thread(target=write_evidence, name="evidence-writer")
            writer.start()
            self.assertTrue(entered.wait(5), "evidence operation did not reach prepared state")
            gardener = threading.Thread(target=apply_preview, name="gardener")
            gardener.start()
            self.assertTrue(gardening_started.wait(5))
            release.set()
            writer.join(5)
            gardener.join(5)

        self.assertFalse(writer.is_alive())
        self.assertFalse(gardener.is_alive())
        self.assertEqual(outcomes["writer"]["outcome"], "applied")
        self.assertEqual(outcomes["garden"]["items"][0]["outcome"], "conflict")
        self.assertIn("changed", source_path.read_text(encoding="utf-8"))
        self.assertEqual(
            (self.root / "reviews" / "inbox.md").read_bytes().count(b"- Status: resolved"),
            0,
        )

    def test_resolution_preserves_unrelated_queue_bytes_and_undo_keeps_created_history_file(self) -> None:
        first = self.add_review("0000000000000003", "Selected decision")
        second = self.add_review("0000000000000004", "Unrelated decision")
        self.add_resolution_source("0000000000000003", "resolve-selected")
        self.commit_fixture("review queue and evidence")
        inbox_before = (self.root / "reviews" / "inbox.md").read_bytes()
        generation_before = self.vault._read_wiki_source_generation()
        self.assertNotIn((self.root / "reviews" / "resolved.md").as_posix(), [str(p) for p in self.root.rglob("resolved.md")])
        proposal = self.previews()[0]

        result = self.vault.apply_gardening(
            proposals=[proposal], operation_id="garden-resolve"
        )

        item = result["items"][0]
        self.assertEqual(item["outcome"], "applied")
        self.assertGreater(self.vault._read_wiki_source_generation(), generation_before)
        self.assertEqual(item["operation_id"], "garden-resolve-1")
        self.assertEqual(item["undo_id"], "garden-resolve-1-undo")
        resolved_inbox = (self.root / "reviews" / "inbox.md").read_bytes()
        self.assertIn(
            first.replace("- Status: unresolved", "- Status: resolved").encode(),
            resolved_inbox,
        )
        self.assertIn(second.encode(), resolved_inbox)
        resolved_path = self.root / "reviews" / "resolved.md"
        self.assertTrue(resolved_path.read_text(encoding="utf-8").startswith("# Resolved Reviews\n"))
        self.assertNotIn("raw/memory-operations", json.dumps(result))

        undone = self.vault.undo_memory_operation(
            operation_id=item["operation_id"],
            undo_id=item["undo_id"],
            reason="undo test",
        )

        self.assertEqual(undone["outcome"], "applied")
        self.assertEqual((self.root / "reviews" / "inbox.md").read_bytes(), inbox_before)
        self.assertEqual(resolved_path.read_bytes(), b"# Resolved Reviews\n")

    def test_two_review_resolutions_are_rejected_as_overlapping_before_any_commit(self) -> None:
        self.add_review("0000000000000005", "First review")
        self.add_review("0000000000000006", "Second review")
        self.add_resolution_source("0000000000000005", "resolve-first")
        self.add_resolution_source("0000000000000006", "resolve-second")
        self.commit_fixture("two review candidates")
        proposals = [
            proposal
            for proposal in self.current_candidates()
            if proposal["kind"] == "resolve_review"
        ]
        self.assertEqual(len(proposals), 2)
        head_before = self.git("rev-parse", "HEAD")

        result = self.vault.apply_gardening(
            proposals=proposals, operation_id="garden-overlap"
        )

        self.assertEqual([item["outcome"] for item in result["items"]], ["conflict", "conflict"])
        self.assertTrue(
            all(
                item["conflicts"][0]["reason"] == "overlapping_targets"
                for item in result["items"]
            )
        )
        self.assertEqual(self.git("rev-parse", "HEAD"), head_before)

    def test_same_batch_retry_is_idempotent_but_reordering_cannot_reuse_child_ids(self) -> None:
        first_path, first_before = self.add_archive_page("archive-first")
        second_path, second_before = self.add_archive_page("archive-second")
        self.commit_fixture("two archive candidates")
        proposals = self.previews()
        self.assertEqual(len(proposals), 2)
        applied = self.vault.apply_gardening(
            proposals=proposals, operation_id="garden-replay"
        )
        committed_head = self.git("rev-parse", "HEAD")

        retried = self.vault.apply_gardening(
            proposals=proposals, operation_id="garden-replay"
        )
        reordered = self.vault.apply_gardening(
            proposals=list(reversed(proposals)), operation_id="garden-replay"
        )

        self.assertEqual([item["outcome"] for item in applied["items"]], ["applied", "applied"])
        self.assertEqual([item["outcome"] for item in retried["items"]], ["already_applied", "already_applied"])
        self.assertEqual(self.git("rev-parse", "HEAD"), committed_head)
        self.assertEqual([item["outcome"] for item in reordered["items"]], ["conflict", "conflict"])
        self.assertEqual(self.git("rev-parse", "HEAD"), committed_head)
        self.assertNotEqual((self.root / first_path).read_bytes(), first_before)
        self.assertNotEqual((self.root / second_path).read_bytes(), second_before)

    def test_failed_second_item_keeps_first_commit_and_second_preimage(self) -> None:
        first_path, first_before = self.add_archive_page("batch-first")
        second_path, second_before = self.add_archive_page("batch-second")
        self.commit_fixture("two archive candidates")
        proposals = self.previews()
        first_applied_path = proposals[0]["targets"][0]
        second_failed_path = proposals[1]["targets"][0]
        from second_brain_mcp.memory_operation_git import GitOperationError
        from second_brain_mcp.memory_operations import commit_exact_paths

        def fail_second(*args, **kwargs):
            if kwargs.get("operation_id") == "garden-partial-2":
                raise GitOperationError("injected second item commit failure")
            return commit_exact_paths(*args, **kwargs)

        with patch("second_brain_mcp.memory_operations.commit_exact_paths", side_effect=fail_second):
            result = self.vault.apply_gardening(
                proposals=proposals, operation_id="garden-partial"
            )

        self.assertEqual(result["items"][0]["outcome"], "applied")
        self.assertEqual(result["items"][1]["outcome"], "conflict")
        original = {first_path: first_before, second_path: second_before}
        self.assertNotEqual((self.root / first_applied_path).read_bytes(), original[first_applied_path])
        self.assertEqual((self.root / second_failed_path).read_bytes(), original[second_failed_path])

    def test_apply_and_undo_consolidation_retains_then_restores_source_lineage(self) -> None:
        first_path, first_before, second_path, second_before = self.add_duplicate_pages()
        self.commit_fixture("duplicate canonical facts")
        proposal = next(item for item in self.previews() if item["kind"] == "consolidate")

        applied = self.vault.apply_gardening(
            proposals=[proposal], operation_id="garden-consolidate"
        )

        item = applied["items"][0]
        self.assertEqual(item["outcome"], "applied")
        target = next(path for path in item["changed_paths"] if path not in {first_path, second_path})
        self.assertIn("source_lineage_json:", (self.root / target).read_text(encoding="utf-8"))
        self.assertIn("consolidated_into:", (self.root / first_path).read_text(encoding="utf-8"))

        undone = self.vault.undo_memory_operation(
            operation_id=item["operation_id"], undo_id=item["undo_id"], reason="undo test"
        )

        self.assertEqual(undone["outcome"], "applied")
        self.assertEqual((self.root / first_path).read_bytes(), first_before)
        self.assertEqual((self.root / second_path).read_bytes(), second_before)
        self.assertIn("status: archived", (self.root / target).read_text(encoding="utf-8"))

    def test_disabled_write_gate_rejects_without_provider_or_file_changes(self) -> None:
        self.add_archive_page("write-disabled")
        self.commit_fixture("archive candidate")
        proposal = self.previews()[0]
        read_only = Vault(self.root, write_enabled=False, openai_enabled=False)
        head_before = self.git("rev-parse", "HEAD")

        with self.assertRaisesRegex(ValueError, "write tools are disabled"):
            read_only.apply_gardening(
                proposals=[proposal], operation_id="garden-disabled"
            )

        self.assertEqual(self.git("rev-parse", "HEAD"), head_before)
        self.assertEqual(list((self.root / "raw" / "memory-operations").glob("*")) if (self.root / "raw" / "memory-operations").exists() else [], [])

    def test_undo_refuses_to_overwrite_later_canonical_edit(self) -> None:
        relative, before = self.add_archive_page("later-edit")
        self.commit_fixture("archive candidate")
        proposal = self.previews()[0]
        item = self.vault.apply_gardening(
            proposals=[proposal], operation_id="garden-later-edit"
        )["items"][0]
        path = self.root / relative
        path.write_bytes(path.read_bytes() + b"Later owner edit.\n")
        self.commit_fixture("later edit")
        postimage = path.read_bytes()

        result = self.vault.undo_memory_operation(
            operation_id=item["operation_id"],
            undo_id="undo-later-edit",
            reason="guarded undo",
        )

        self.assertEqual(result["outcome"], "conflict")
        self.assertEqual(path.read_bytes(), postimage)
        self.assertNotEqual(postimage, before)

    def test_undo_refuses_to_remove_a_later_review_from_shared_queue(self) -> None:
        self.add_review("0000000000000009", "Gardener selected review")
        self.add_resolution_source("0000000000000009", "resolve-before-append")
        self.commit_fixture("review and evidence")
        proposal = self.previews()[0]
        item = self.vault.apply_gardening(
            proposals=[proposal], operation_id="garden-before-append"
        )["items"][0]
        self.add_review("0000000000000010", "Later appended review")
        self.commit_fixture("append unrelated review")
        inbox_after_append = (self.root / "reviews" / "inbox.md").read_bytes()

        result = self.vault.undo_memory_operation(
            operation_id=item["operation_id"],
            undo_id="undo-before-append",
            reason="guard shared review queue",
        )

        self.assertEqual(result["outcome"], "conflict")
        self.assertEqual((self.root / "reviews" / "inbox.md").read_bytes(), inbox_after_append)
        self.assertIn(b"Later appended review", inbox_after_append)

    def test_operation_recovery_rolls_back_interrupted_review_history_creation(self) -> None:
        self.add_review("0000000000000007", "Interrupted resolution")
        self.add_resolution_source("0000000000000007", "resolve-interrupted")
        self.commit_fixture("review and evidence")
        inbox_before = (self.root / "reviews" / "inbox.md").read_bytes()
        proposal = self.previews()[0]

        class SimulatedCrash(BaseException):
            pass

        def crash_after_inbox_replace(point: str) -> None:
            if point == "after_replace:reviews/inbox.md":
                raise SimulatedCrash()

        with patch("second_brain_mcp.memory_operations._fault_point", side_effect=crash_after_inbox_replace):
            with self.assertRaises(SimulatedCrash):
                self.vault.apply_gardening(
                    proposals=[proposal], operation_id="garden-interrupted"
                )

        recovered = recover_operations(self.root)

        self.assertEqual((self.root / "reviews" / "inbox.md").read_bytes(), inbox_before)
        self.assertFalse((self.root / "reviews" / "resolved.md").exists())
        self.assertTrue(recovered)

    def test_review_queue_paths_are_exact_and_operation_kind_scoped(self) -> None:
        from second_brain_mcp.memory_operation_validation import validate_canonical_path

        for relative in ("reviews/inbox.md", "reviews/resolved.md"):
            self.assertEqual(
                validate_canonical_path(self.root, relative, operation_kind="gardening"),
                relative,
            )
            with self.assertRaises(ValueError):
                validate_canonical_path(self.root, relative, operation_kind="update")
        with self.assertRaises(ValueError):
            validate_canonical_path(
                self.root, "reviews/other.md", operation_kind="gardening"
            )


if __name__ == "__main__":
    unittest.main()
