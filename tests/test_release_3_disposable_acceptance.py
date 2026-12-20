from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.backup_second_brain import create_backup, read_manifest, restore_backup
from second_brain_mcp.vault import Vault


class Release3DisposableAcceptanceTests(unittest.TestCase):
    def test_connection_gardening_undo_and_backup_restore_journey(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_name:
            temporary = Path(temporary_name)
            root = temporary / "vault"
            self._seed_vault(root)
            vault = Vault(root, write_enabled=True, openai_enabled=False)

            with patch(
                "urllib.request.urlopen",
                side_effect=AssertionError("provider/network calls are disabled"),
            ) as outbound:
                result = self._run_journey(vault, root, temporary)

            outbound.assert_not_called()
            self.assertEqual(result["garden_outcome"], "applied")
            self.assertEqual(result["undo_outcome"], "applied")
            self.assertEqual(result["original_replay"], "already_applied")
            self.assertEqual(result["restore_replay"], "operation_commit_missing")

    def _run_journey(
        self, vault: Vault, root: Path, temporary: Path
    ) -> dict[str, str]:
        ingested = vault.ingest_source(
            title="Atlas migration acceptance source",
            content="Atlas migration coordinates climate data through a staged rollout.",
            source_uri="https://example.invalid/atlas-migration",
            source_type="web",
            privacy="personal",
        )
        guidance = ingested["connection_guidance"]
        self.assertEqual(guidance["tool"], "connect_source_to_projects")
        source_path = guidance["source_path"]
        raw_path = root / source_path
        summary_path = root / ingested["summary_path"]
        raw_before = raw_path.read_bytes()
        summary_before = summary_path.read_bytes()

        connected = vault.connect_source_to_projects(
            source_path, project_paths=["wiki/projects/atlas.md"]
        )
        self.assertEqual(connected["status"], "ok")
        self.assertEqual(len(connected["connections"]), 1)
        connection = connected["connections"][0]
        self.assertTrue(connection["proposal_only"])
        approved = "The Atlas project tracks staged migration planning for climate data."
        review_title = "Connect Atlas source to the Atlas project"
        review_body = "\n".join(
            (
                "User-selected source-to-project connection for human review.",
                f"Proposed connection: {approved}",
                "Source citation: "
                + json.dumps(connection["source_citations"][0], sort_keys=True),
                "Project citation: "
                + json.dumps(connection["project_citations"][0], sort_keys=True),
                "- Provenance JSON: "
                + json.dumps(
                    {
                        "sources": [
                            source_path,
                            ingested["summary_path"],
                            "wiki/projects/atlas.md",
                        ],
                        "trust_zone": "reviewed",
                        "speaker": "user",
                        "speaker_role": "owner",
                    },
                    sort_keys=True,
                ),
            )
        )
        review = vault.append_review(review_title, review_body)
        promoted = vault.promote_review_to_memory(
            title=review_title,
            page_type="idea",
            content=approved,
            review_id=review["review_id"],
        )
        self.assertTrue(promoted["memory_path"])
        self.assertIn(approved, (root / promoted["memory_path"]).read_text(encoding="utf-8"))
        self.assertIn(source_path, (root / promoted["memory_path"]).read_text(encoding="utf-8"))
        self.assertEqual(raw_path.read_bytes(), raw_before)
        self.assertEqual(summary_path.read_bytes(), summary_before)
        self.assertEqual(
            vault._frontmatter(summary_before.decode("utf-8"))["trust_zone"],
            "external",
        )

        vault.rebuild_retrieval_index()
        facts_before = self._canonical_facts(vault)
        markdown_before = self._canonical_review_snapshot(root)
        garden = vault.garden_memory(scope="atlas", limit=5)
        self.assertLessEqual(len(garden["proposals"]), 5)
        proposals = [
            proposal
            for proposal in garden["proposals"]
            if proposal["kind"] == "resolve_review"
            and any(
                evidence.get("review_id") == "1111111111111111"
                for evidence in proposal["evidence"]
            )
        ]
        self.assertEqual(len(proposals), 1)

        parent_id = "r3-acceptance-garden"
        applied = vault.apply_gardening(proposals=proposals, operation_id=parent_id)
        item = applied["items"][0]
        self.assertEqual(item["outcome"], "applied")
        self.assertEqual(item["operation_id"], parent_id + "-1")
        self.assertEqual(item["undo_id"], item["operation_id"] + "-undo")
        self.assertIn(
            b"- Status: resolved",
            (root / "reviews" / "inbox.md").read_bytes(),
        )
        self.assertNotEqual(
            (root / "reviews" / "inbox.md").read_bytes(),
            markdown_before["reviews/inbox.md"],
        )
        undone = vault.undo_memory_operation(
            operation_id=item["operation_id"],
            undo_id=item["undo_id"],
            reason="Restore the disposable queue before backup.",
        )
        self.assertEqual(undone["outcome"], "applied")
        self.assertEqual(self._canonical_review_snapshot(root), markdown_before)
        self.assertEqual(raw_path.read_bytes(), raw_before)
        self.assertEqual(summary_path.read_bytes(), summary_before)

        original_after_undo = self._canonical_review_snapshot(root)
        original_history = self._operation_history_snapshot(root)
        original_head = self._git(root, "rev-parse", "HEAD")
        original_replay = vault.undo_memory_operation(
            operation_id=item["operation_id"],
            undo_id=item["undo_id"],
            reason="Restore the disposable queue before backup.",
        )
        self.assertEqual(original_replay["outcome"], "already_applied")
        self.assertEqual(self._canonical_review_snapshot(root), original_after_undo)
        self.assertEqual(self._operation_history_snapshot(root), original_history)
        self.assertEqual(self._git(root, "rev-parse", "HEAD"), original_head)

        vault.rebuild_retrieval_index()
        self.assertEqual(self._canonical_facts(vault), facts_before)

        archive = create_backup(root, temporary / "backups", service_unit=None)
        manifest = read_manifest(archive)
        archived_paths = {entry["path"] for entry in manifest["files"]}
        child_id = item["operation_id"]
        undo_id = item["undo_id"]
        required_history = {
            f"raw/memory-operations/{child_id}/manifest.json",
            f"raw/memory-operations/{undo_id}/manifest.json",
        }
        self.assertTrue(required_history <= archived_paths)
        self.assertIn("reviews/inbox.md", archived_paths)
        self.assertIn("reviews/resolved.md", archived_paths)
        self.assertIn(ingested["summary_path"], archived_paths)
        self.assertNotIn(source_path, archived_paths)

        restored = temporary / "restored-vault"
        restore_backup(archive, restored)
        self.assertEqual(self._canonical_review_snapshot(restored), markdown_before)
        self.assertTrue(
            all((restored / path).is_file() for path in required_history)
        )
        self.assertFalse((restored / source_path).exists())
        restored_summary = restored / ingested["summary_path"]
        self.assertEqual(restored_summary.read_bytes(), summary_before)
        self.assertEqual(
            Vault(restored)._frontmatter(summary_before.decode("utf-8"))["trust_zone"],
            "external",
        )

        (restored / ".second-brain-cache" / "retrieval.sqlite3").unlink(
            missing_ok=True
        )
        restored_vault = Vault(restored, write_enabled=True, openai_enabled=False)
        restored_vault.rebuild_retrieval_index()
        self.assertEqual(self._canonical_facts(restored_vault), facts_before)
        restored_before_replay = self._canonical_review_snapshot(restored)
        restored_history = self._operation_history_snapshot(restored)
        replay = restored_vault.undo_memory_operation(
            operation_id=child_id,
            undo_id=undo_id,
            reason="Restore the disposable queue before backup.",
        )
        self.assertEqual(replay["outcome"], "conflict", replay)
        self.assertEqual(
            {(item["path"], item["reason"]) for item in replay["conflicts"]},
            {
                ("reviews/inbox.md", "operation_commit_missing"),
                ("reviews/resolved.md", "operation_commit_missing"),
            },
        )
        self.assertEqual(self._canonical_review_snapshot(restored), restored_before_replay)
        self.assertEqual(self._operation_history_snapshot(restored), restored_history)
        self.assertFalse((restored / ".git").exists())
        self.assertEqual(raw_path.read_bytes(), raw_before)

        return {
            "garden_outcome": str(item["outcome"]),
            "undo_outcome": str(undone["outcome"]),
            "original_replay": str(original_replay["outcome"]),
            "restore_replay": str(
                sorted({item["reason"] for item in replay["conflicts"]})[0]
            ),
        }

    def _seed_vault(self, root: Path) -> None:
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / "reviews").mkdir()
        (root / "wiki" / "index.md").write_text("# Wiki\n", encoding="utf-8")
        (root / "wiki" / "projects" / "atlas.md").write_text(
            "---\ntype: project\ntitle: Atlas Migration\nscope: atlas\n"
            "status: active\nprivacy: personal\ntrust_zone: canonical\n---\n\n"
            "The user prefers weekly Atlas migration updates. Atlas migration "
            "coordinates climate data through staged rollout.\n",
            encoding="utf-8",
        )
        review_id = "1111111111111111"
        (root / "wiki" / "decisions" / "atlas-resolution.md").write_text(
            "---\ntype: decision\ntitle: Atlas resolved decision\nscope: atlas\n"
            "status: active\nprivacy: personal\ntrust_zone: canonical\n"
            "resolves_reviews:\n  - 1111111111111111\n---\n\n"
            "The user prefers a staged Atlas migration rollout.\n",
            encoding="utf-8",
        )
        (root / "reviews" / "inbox.md").write_text(
            "# Review Inbox\n\n"
            "## [2026-09-24T00:00:00Z] Resolve Atlas decision\n\n"
            f"- Review ID: {review_id}\n"
            "- Status: unresolved\n"
            "- Privacy: personal\n"
            '- Provenance JSON: {"scope":"atlas"}\n'
            "- Context: Confirm the Atlas decision.\n\n",
            encoding="utf-8",
        )
        (root / "reviews" / "resolved.md").write_text(
            "# Resolved Reviews\n", encoding="utf-8"
        )
        self._git(root, "init", "-q", "--initial-branch=main")
        self._git(root, "config", "user.name", "R3 Disposable Acceptance")
        self._git(root, "config", "user.email", "r3-acceptance@example.invalid")
        self._git(root, "add", "wiki", "reviews")
        self._git(root, "commit", "-q", "-m", "seed disposable release 3 vault")

    @staticmethod
    def _git(root: Path, *args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=root,
            check=True,
            text=True,
            capture_output=True,
        )
        return result.stdout.strip()

    @staticmethod
    def _canonical_review_snapshot(root: Path) -> dict[str, bytes]:
        return {
            path.relative_to(root).as_posix(): path.read_bytes()
            for base in (root / "wiki", root / "reviews")
            for path in sorted(base.rglob("*.md"))
            if path.is_file()
        }

    @staticmethod
    def _operation_history_snapshot(root: Path) -> dict[str, bytes]:
        history = root / "raw" / "memory-operations"
        if not history.is_dir():
            return {}
        return {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(history.rglob("*"))
            if path.is_file()
        }

    @staticmethod
    def _canonical_facts(vault: Vault) -> str:
        result = vault.query_memory_graph(as_of="2026-09-24", limit=200)
        if not result["claims"]:
            raise AssertionError("disposable canonical fixture should produce claims")
        return json.dumps(
            {key: result[key] for key in ("claims", "relationships")},
            sort_keys=True,
            separators=(",", ":"),
        )


if __name__ == "__main__":
    unittest.main()
