from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
import hashlib
import subprocess
from unittest.mock import patch

from second_brain_mcp.memory_operations import (
    FileChange,
    OperationRecoveryError,
    apply_operation,
    recover_operations,
)
from second_brain_mcp.frontmatter import parse_frontmatter
from second_brain_mcp.server import Vault
from second_brain_mcp.mutation_coordinator import MutationCoordinator


class SimulatedCrash(BaseException):
    pass


class VaultUpdateTests(unittest.TestCase):
    def make_git_root(self) -> tuple[Path, Path, bytes]:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name) / "vault"
        root.mkdir()
        page = root / "wiki" / "topic.md"
        page.parent.mkdir()
        before = b"---\ntitle: Topic\ntype: concept\n---\nOldmarker.\n"
        page.write_bytes(before)
        commands = [
            ["git", "init", "-q", "--initial-branch=main"],
            ["git", "config", "user.name", "Test User"],
            ["git", "config", "user.email", "test@example.invalid"],
            ["git", "add", "wiki/topic.md"],
            ["git", "commit", "-q", "-m", "seed"],
        ]
        for command in commands:
            subprocess.run(command, cwd=root, check=True, capture_output=True)
        return root, page, before

    def test_update_memory_commits_reciprocal_future_effective_history_once(self) -> None:
        root, page, before = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        digest = hashlib.sha256(before).hexdigest()

        result = vault.update_memory(
            operation_id="replace-topic-1",
            previous_paths=["wiki/topic.md", "wiki/topic.md"],
            expected_hashes={"wiki/topic.md": digest},
            title="Updated Topic",
            content="Newmarker.",
            reason="The topic changed.",
            scope="global",
            effective_at="2026-10-01",
        )

        self.assertEqual(result["outcome"], "applied")
        updated = page.read_text(encoding="utf-8")
        updated_frontmatter = parse_frontmatter(updated) or {}
        self.assertEqual(updated_frontmatter["valid_until"], "2026-10-01T00:00:00Z")
        self.assertIn(result["path"], updated_frontmatter["superseded_by"])
        replacement = (root / result["path"]).read_text(encoding="utf-8")
        replacement_frontmatter = parse_frontmatter(replacement) or {}
        self.assertEqual(replacement_frontmatter["valid_from"], "2026-10-01T00:00:00Z")
        self.assertEqual(replacement_frontmatter["supersedes"], '["wiki/topic.md"]')
        self.assertIn("Newmarker.", replacement)
        self.assertEqual(vault._read_wiki_source_generation(), 1)

        replay = vault.update_memory(
            operation_id="replace-topic-1",
            previous_paths=["wiki/topic.md"],
            expected_hashes={"wiki/topic.md": digest},
            title="Updated Topic",
            content="Newmarker.",
            reason="The topic changed.",
            scope="global",
            effective_at="2026-10-01",
        )
        self.assertEqual(replay["outcome"], "already_applied")
        self.assertEqual(replay["path"], result["path"])

        reused = vault.update_memory(
            operation_id="replace-topic-1",
            previous_paths=["wiki/topic.md"],
            expected_hashes={"wiki/topic.md": digest},
            title="Updated Topic",
            content="Different payload.",
            reason="The topic changed.",
            scope="global",
            effective_at="2026-10-01",
        )
        self.assertEqual(reused["outcome"], "conflict")
        self.assertEqual(reused["conflicts"][0]["reason"], "operation_id_reused")
        self.assertEqual(vault._read_wiki_source_generation(), 1)

    def test_updates_with_shared_id_prefix_chain_and_replay_legacy_history(self) -> None:
        root, page, before = self.make_git_root()
        vault = Vault(root, write_enabled=True)
        common = dict(title="Topic", content="First update.", reason="Correction.",
                      scope="global", effective_at="2026-10-01")
        path = "wiki/topic.md"
        first = dict(common, operation_id="shared-prefix-one", previous_paths=[path],
                     expected_hashes={path: hashlib.sha256(before).hexdigest()})
        legacy = "wiki/2026-10-01-topic-shared-prefi.md"
        with patch("second_brain_mcp.memory_update_service._replacement_path", return_value=legacy):
            self.assertEqual(vault.update_memory(**first)["path"], legacy)
        legacy_replay = vault.update_memory(**first)
        self.assertEqual((legacy_replay["outcome"], legacy_replay["path"]), ("already_applied", legacy))
        second = dict(common, operation_id="shared-prefix-two", previous_paths=[legacy],
                      expected_hashes={legacy: hashlib.sha256((root / legacy).read_bytes()).hexdigest()})
        successor = vault.update_memory(**second)
        self.assertEqual(successor["outcome"], "applied")
        self.assertNotEqual(successor["path"], legacy)
        replay = vault.update_memory(**second)
        self.assertEqual((replay["outcome"], replay["path"]), ("already_applied", successor["path"]))

    def test_update_memory_requires_exact_hashes_and_explicit_cross_scope(self) -> None:
        root, page, before = self.make_git_root()
        page.write_text(
            "---\ntitle: Topic\ntype: concept\nscope: nebula\n---\nOldmarker.\n",
            encoding="utf-8",
        )
        page.write_bytes(page.read_bytes())
        digest = hashlib.sha256(page.read_bytes()).hexdigest()
        vault = Vault(root, write_enabled=True)

        with self.assertRaisesRegex(ValueError, "scope"):
            vault.update_memory(
                operation_id="wrong-scope",
                previous_paths=["wiki/topic.md"],
                expected_hashes={"wiki/topic.md": digest},
                title="Topic",
                content="Newmarker.",
                reason="Scope must be explicit.",
                scope="atlas",
                effective_at="2026-10-01",
            )

        with self.assertRaisesRegex(ValueError, "exactly match"):
            vault.update_memory(
                operation_id="wrong-hashes",
                previous_paths=["wiki/topic.md"],
                expected_hashes={},
                title="Topic",
                content="Newmarker.",
                reason="Hash is required.",
                scope="atlas",
                effective_at="2026-10-01",
                allow_cross_scope=True,
            )

        result = vault.update_memory(
            operation_id="cross-scope-ok",
            previous_paths=["wiki/topic.md"],
            expected_hashes={"wiki/topic.md": digest},
            title="Topic",
            content="Newmarker.",
            reason="The user explicitly selected the destination scope.",
            scope="atlas",
            effective_at="2026-10-01",
            allow_cross_scope=True,
        )
        self.assertEqual(result["outcome"], "applied")
        self.assertEqual((parse_frontmatter(page.read_text()) or {})["scope"], "nebula")
        self.assertEqual(
            (parse_frontmatter((root / result["path"]).read_text()) or {})["scope"],
            "atlas",
        )

    def test_update_memory_rejects_protected_or_malformed_predecessors(self) -> None:
        root, page, _before = self.make_git_root()
        page.write_text(
            "---\ntitle: Topic\ntype: person\nscope: global\n---\nPrivate fact.\n",
            encoding="utf-8",
        )
        digest = hashlib.sha256(page.read_bytes()).hexdigest()
        vault = Vault(root, write_enabled=True)

        with self.assertRaisesRegex(ValueError, "canonical or reviewed"):
            vault.update_memory(
                operation_id="protected-topic",
                previous_paths=["wiki/topic.md"],
                expected_hashes={"wiki/topic.md": digest},
                title="Topic",
                content="Newmarker.",
                reason="Protected pages are unsupported.",
                scope="global",
                effective_at="2026-10-01",
            )

        with self.assertRaisesRegex(ValueError, "ISO"):
            vault.update_memory(
                operation_id="bad-date-topic",
                previous_paths=["wiki/topic.md"],
                expected_hashes={"wiki/topic.md": digest},
                title="Topic",
                content="Newmarker.",
                reason="Malformed effective date.",
                scope="global",
                effective_at="soon",
                allow_cross_scope=True,
            )

    def test_read_page_does_not_expose_operation_history(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "vault"
            record = root / "raw" / "memory-operations" / "op-1" / "before.md"
            record.parent.mkdir(parents=True)
            record.write_text("private prior memory\n", encoding="utf-8")

            with self.assertRaises(ValueError):
                Vault(root).read_page("raw/memory-operations/op-1/before.md")

    def test_committed_operation_invalidates_another_vault_retrieval_cache(self) -> None:
        root, page, before = self.make_git_root()
        reader = Vault(root)
        reader.rebuild_retrieval_index()
        reader._ensure_fresh_retrieval_index()
        writer = Vault(root)
        after = before.replace(b"Oldmarker.", b"Newmarker.")

        applied = apply_operation(
            root,
            operation_id="cross-vault-refresh",
            kind="revise",
            changes=[FileChange("wiki/topic.md", hashlib.sha256(before).hexdigest(), after)],
            metadata={"reason": "cross-Vault cache invalidation"},
        )

        self.assertEqual(applied["outcome"], "applied")
        self.assertTrue(reader._ensure_fresh_retrieval_index())
        results = reader.search_wiki("Newmarker")
        self.assertEqual([item["path"] for item in results], ["wiki/topic.md"])
        self.assertEqual(page.read_bytes(), after)
        self.assertEqual(writer._read_wiki_source_generation(), reader._read_wiki_source_generation())

    def test_preflight_conflict_does_not_advance_shared_source_generation(self) -> None:
        root, _page, before = self.make_git_root()
        writer = Vault(root)
        generation = writer._read_wiki_source_generation()

        result = apply_operation(
            root,
            operation_id="stale-preflight",
            kind="revise",
            changes=[FileChange("wiki/topic.md", "0" * 64, b"stale\n")],
            metadata={"reason": "stale caller"},
        )

        self.assertEqual(result["outcome"], "conflict")
        self.assertEqual(writer._read_wiki_source_generation(), generation)
        self.assertEqual((root / "wiki/topic.md").read_bytes(), before)

    def test_recovery_that_restores_partial_operation_advances_generation(self) -> None:
        root, page, before = self.make_git_root()
        generation = Vault(root)._read_wiki_source_generation()
        after = before.replace(b"Oldmarker.", b"Partially written.")

        def interrupt_after_replace(point: str) -> None:
            if point == "after_replace:wiki/topic.md":
                raise SimulatedCrash()

        with patch("second_brain_mcp.memory_operations._fault_point", side_effect=interrupt_after_replace):
            with self.assertRaises(SimulatedCrash):
                apply_operation(
                    root,
                    operation_id="recovery-generation",
                    kind="revise",
                    changes=[FileChange("wiki/topic.md", hashlib.sha256(before).hexdigest(), after)],
                    metadata={"reason": "recovery generation"},
                )

        reader = Vault(root)
        self.assertEqual(reader.read_page("wiki/topic.md").encode(), before)
        self.assertEqual(recover_operations(root), [])
        self.assertGreater(reader._read_wiki_source_generation(), generation)

    def test_conflicting_pending_recovery_gates_reads_without_overwriting_external_edit(self) -> None:
        root, page, before = self.make_git_root()
        after = before.replace(b"Oldmarker.", b"Partial.")

        def interrupt(point: str) -> None:
            if point == "after_replace:wiki/topic.md":
                raise SimulatedCrash()

        with patch("second_brain_mcp.memory_operations._fault_point", side_effect=interrupt):
            with self.assertRaises(SimulatedCrash):
                apply_operation(
                    root,
                    operation_id="conflicted-recovery",
                    kind="revise",
                    changes=[FileChange("wiki/topic.md", hashlib.sha256(before).hexdigest(), after)],
                    metadata={"reason": "conflict gate"},
                )

        external = b"external edit must survive\n"
        page.write_bytes(external)
        with self.assertRaises(OperationRecoveryError):
            Vault(root).read_page("wiki/topic.md")
        self.assertEqual(page.read_bytes(), external)

    def test_read_admission_rechecks_pending_after_waiting_for_initial_probe(self) -> None:
        root, page, before = self.make_git_root()
        reader = Vault(root)
        initial_probe_finished = threading.Event()
        resume_reader = threading.Event()
        observed: list[bytes] = []
        failures: list[BaseException] = []
        original_ensure = MutationCoordinator.ensure_recovered

        def paused_first_probe(coordinator: MutationCoordinator):
            if not initial_probe_finished.is_set():
                initial_probe_finished.set()
                if not resume_reader.wait(timeout=5):
                    raise TimeoutError("test did not resume reader admission")
                return []
            return original_ensure(coordinator)

        def read_snapshot() -> None:
            try:
                with reader._wiki_source_read_lock():
                    observed.append(page.read_bytes())
            except BaseException as exc:
                failures.append(exc)

        thread = threading.Thread(target=read_snapshot, daemon=True)
        with patch.object(MutationCoordinator, "ensure_recovered", new=paused_first_probe):
            thread.start()
            self.assertTrue(initial_probe_finished.wait(timeout=5))

            partial = before.replace(b"Oldmarker.", b"Partial.")

            def interrupt_after_replace(point: str) -> None:
                if point == "after_replace:wiki/topic.md":
                    raise SimulatedCrash()

            with patch("second_brain_mcp.memory_operations._fault_point", side_effect=interrupt_after_replace):
                with self.assertRaises(SimulatedCrash):
                    apply_operation(
                        root,
                        operation_id="admission-race",
                        kind="revise",
                        changes=[FileChange("wiki/topic.md", hashlib.sha256(before).hexdigest(), partial)],
                        metadata={"reason": "recover before read admission"},
                    )

            self.assertEqual(page.read_bytes(), partial)
            resume_reader.set()
            thread.join(timeout=5)

        self.assertFalse(thread.is_alive(), "reader admission did not finish")
        self.assertEqual(failures, [])
        self.assertEqual(observed, [before])
        self.assertEqual(page.read_bytes(), before)
        self.assertEqual(recover_operations(root), [])

    def test_mutation_admission_rechecks_pending_after_initial_probe(self) -> None:
        root, page, before = self.make_git_root()
        writer = Vault(root)
        initial_probe_finished = threading.Event()
        resume_mutation = threading.Event()
        observed: list[bytes] = []
        failures: list[BaseException] = []
        original_ensure = MutationCoordinator.ensure_recovered

        def paused_first_probe(coordinator: MutationCoordinator):
            if not initial_probe_finished.is_set():
                initial_probe_finished.set()
                if not resume_mutation.wait(timeout=5):
                    raise TimeoutError("test did not resume mutation admission")
                return []
            return original_ensure(coordinator)

        def mutate_snapshot() -> None:
            try:
                with writer._mutation_lock():
                    observed.append(page.read_bytes())
            except BaseException as exc:
                failures.append(exc)

        thread = threading.Thread(target=mutate_snapshot, daemon=True)
        with patch.object(MutationCoordinator, "ensure_recovered", new=paused_first_probe):
            thread.start()
            self.assertTrue(initial_probe_finished.wait(timeout=5))
            partial = before.replace(b"Oldmarker.", b"Partial.")

            def interrupt_after_replace(point: str) -> None:
                if point == "after_replace:wiki/topic.md":
                    raise SimulatedCrash()

            with patch("second_brain_mcp.memory_operations._fault_point", side_effect=interrupt_after_replace):
                with self.assertRaises(SimulatedCrash):
                    apply_operation(
                        root,
                        operation_id="mutation-admission-race",
                        kind="revise",
                        changes=[FileChange("wiki/topic.md", hashlib.sha256(before).hexdigest(), partial)],
                        metadata={"reason": "recover before mutation admission"},
                    )

            self.assertEqual(page.read_bytes(), partial)
            resume_mutation.set()
            thread.join(timeout=5)

        self.assertFalse(thread.is_alive(), "mutation admission did not finish")
        self.assertEqual(failures, [])
        self.assertEqual(observed, [before])
        self.assertEqual(page.read_bytes(), before)
        self.assertEqual(recover_operations(root), [])


if __name__ == "__main__":
    unittest.main()
