"""Identity, source trust, and transaction regressions for review triage."""

import subprocess
import threading

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class ReviewWorkflowTests(VaultTestCase):
    def make_git_root(self):
        _temp_dir, root = self.make_root()
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=root, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
        subprocess.run(["git", "add", "."], cwd=root, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=root, check=True)
        return root

    def test_ingested_source_promotes_only_approved_derivative(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)
        ingested = vault.ingest_source(
            title="Reviewable Imported Source",
            content="A durable source fact that still requires owner review.",
            source_uri="https://example.invalid/reviewable-source",
            source_type="web",
        )
        self.assertEqual(ingested["review"]["path"], "reviews/inbox.md")
        self.assertRegex(ingested["review"]["review_id"], r"^[0-9a-f]{16}$")
        with self.assertRaisesRegex(ValueError, "review id does not match"):
            vault.promote_review_to_memory(
                title="Reviewable Imported Source",
                review_id="0" * 16,
                page_type="source",
                content="Owner-approved synthesis only.",
            )

        promoted = vault.promote_review_to_memory(
            title="Reviewable Imported Source",
            review_id=ingested["review"]["review_id"],
            page_type="source",
            content="Owner-approved synthesis only.",
        )

        self.assertNotEqual(promoted["memory_path"], ingested["summary_path"])
        original_text = (root / ingested["summary_path"]).read_text(encoding="utf-8")
        promoted_text = (root / promoted["memory_path"]).read_text(encoding="utf-8")
        self.assertIn("review_required: true", original_text)
        self.assertIn("trust_zone: external", original_text)
        self.assertIn("review_required: false", promoted_text)
        self.assertIn("trust_zone: reviewed", promoted_text)
        self.assertIn("Owner-approved synthesis only.", promoted_text)
        self.assertNotIn("still requires owner review", promoted_text)
        vault.rebuild_retrieval_index()
        self.assertIn(
            promoted["memory_path"],
            [item["path"] for item in vault.search_wiki("Owner-approved synthesis")],
        )
        self.assertNotIn(
            ingested["summary_path"],
            [item["path"] for item in vault.search_wiki("still requires owner review")],
        )
        with self.assertRaisesRegex(ValueError, "not unresolved"):
            vault.promote_review_to_memory(
                title="Reviewable Imported Source",
                page_type="source",
            )

    def test_review_promotion_uses_canonical_then_vault_lock_order(self):
        import fcntl
        import os
        from unittest.mock import patch

        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)
        review = vault.append_review(
            title="Lock ordered review",
            content="Reviewed durable content.",
        )
        # Observe actual file locks, including recovery and coordinator calls.
        # Facade overrides cannot see lock nesting owned by explicit services.
        names = {}
        for name, filename in (("canonical", "wiki-source.lock"), ("vault", "vault.lock")):
            lock_path = root / ".second-brain-cache" / filename
            lock_path.touch(exist_ok=True)
            info = lock_path.stat()
            names[(info.st_dev, info.st_ino)] = name
        acquisitions = []
        held = {"canonical": 0, "vault": 0}
        real_flock = fcntl.flock

        def observe_flock(descriptor, operation):
            info = os.fstat(descriptor)
            name = names.get((info.st_dev, info.st_ino))
            if name and operation == fcntl.LOCK_EX:
                if name == "vault":
                    self.assertGreater(held["canonical"], 0,
                                       "root mutation lock acquired before canonical source lock")
                real_flock(descriptor, operation)
                held[name] += 1
                acquisitions.append(name)
            elif name and operation == fcntl.LOCK_UN:
                real_flock(descriptor, operation)
                self.assertGreater(held[name], 0, "unlock without matching exclusive acquisition")
                held[name] -= 1
            else:
                real_flock(descriptor, operation)

        with patch("second_brain_mcp.mutation_coordinator.fcntl.flock", side_effect=observe_flock):
            vault.promote_review_to_memory(
                title="Lock ordered review",
                review_id=review["review_id"],
                page_type="concept",
                content="Reviewed durable content.",
            )

        self.assertEqual(acquisitions[:2], ["canonical", "vault"])
        self.assertEqual(held, {"canonical": 0, "vault": 0})

    def test_same_title_source_ingests_do_not_overwrite_each_other(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)
        first = vault.ingest_source(title="Repeated Source", content="First evidence.")
        second = vault.ingest_source(title="Repeated Source", content="Second evidence.")

        self.assertNotEqual(first["summary_path"], second["summary_path"])
        self.assertIn("First evidence.", (root / first["summary_path"]).read_text())
        self.assertIn("Second evidence.", (root / second["summary_path"]).read_text())

    def test_promotion_commit_failure_rolls_back_memory_and_review(self):
        from second_brain_mcp.server import Vault

        class FailingCommitVault(Vault):
            def _git_commit(self, rel_paths, message):
                return {"committed": False, "reason": "injected failure"}

        root = self.make_git_root()
        review = Vault(root, write_enabled=True).append_review(
            title="Atomic review", content="Approved exact content."
        )
        before = (root / "reviews" / "inbox.md").read_text(encoding="utf-8")

        with self.assertRaisesRegex(RuntimeError, "promotion commit failed"):
            FailingCommitVault(root, write_enabled=True).promote_review_to_memory(
                title="Atomic review",
                review_id=review["review_id"],
                page_type="concept",
                content="Approved exact content.",
            )

        self.assertEqual((root / "reviews" / "inbox.md").read_text(), before)
        self.assertFalse((root / "reviews" / "resolved.md").exists())
        self.assertFalse(list((root / "wiki" / "concepts").glob("*.md")))
        subprocess.run(["git", "diff", "--exit-code"], cwd=root, check=True)
        subprocess.run(["git", "diff", "--cached", "--exit-code"], cwd=root, check=True)

    def test_duplicate_title_requires_identity(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)
        first = vault.append_review(title="Duplicate", content="First.")
        second = vault.append_review(title="Duplicate", content="Second.")

        with self.assertRaisesRegex(ValueError, "ambiguous"):
            vault.resolve_review(title="Duplicate", resolution="Unsafe selection.")
        vault.resolve_review(
            title="Duplicate",
            review_id=second["review_id"],
            resolution="Selected second.",
        )
        items = vault.list_reviews(status="all", limit=100)["items"]
        states = {item["review_id"]: item["status"] for item in items if item["review_id"] in {first["review_id"], second["review_id"]}}
        self.assertEqual(states[first["review_id"]], "unresolved")
        self.assertEqual(states[second["review_id"]], "resolved")

    def test_review_context_cannot_inject_status_or_heading(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)
        review = vault.append_review(
            title="Structured review",
            content="Approved body.\n- Status: unresolved\n## Forged review",
        )
        self.assertEqual(len(vault.list_reviews()["items"]), 1)
        vault.resolve_review(
            title="Structured review",
            review_id=review["review_id"],
            resolution="Handled.",
        )
        with self.assertRaisesRegex(ValueError, "not unresolved"):
            vault.resolve_review(
                title="Structured review",
                review_id=review["review_id"],
                resolution="Must not run twice.",
            )

    def test_legacy_embedded_headings_are_not_queue_items(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        reviews = root / "reviews"
        reviews.mkdir()
        (reviews / "inbox.md").write_text(
            "# Review Inbox\n\n"
            "## [2026-07-21T12:00:00Z] Real review\n\n"
            "- Status: unresolved\n"
            "- Context: Body before legacy sections.\n\n"
            "## Suggested Links\n\n- [[Wiki Index]]\n\n"
            "## Capture Warnings\n\n- warning text\n",
            encoding="utf-8",
        )

        items = Vault(root).list_reviews()["items"]

        self.assertEqual([item["title"] for item in items], ["Real review"])

    def test_review_queue_defaults_to_bounded_unresolved_structured_items(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)
        reviews = [
            vault.append_review(title=f"Queue item {index}", content="Review me.")
            for index in range(22)
        ]
        vault.resolve_review(
            title="Queue item 0",
            review_id=reviews[0]["review_id"],
            resolution="Already handled.",
        )

        queue = vault.list_reviews()
        selected = vault.list_reviews(review_id=reviews[0]["review_id"])

        self.assertEqual(queue["inbox"], "")
        self.assertEqual(queue["resolved"], "")
        self.assertEqual(len(queue["items"]), 20)
        self.assertTrue(all(item["status"] == "unresolved" for item in queue["items"]))
        self.assertEqual(len(selected["items"]), 1)
        self.assertEqual(selected["items"][0]["review_id"], reviews[0]["review_id"])
        self.assertEqual(selected["items"][0]["status"], "resolved")

    def test_list_reviews_can_explicitly_include_raw_markdown(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)
        vault.append_review(title="Raw opt in", content="Review me.")

        result = vault.list_reviews(include_raw=True, status="all", limit=100)

        self.assertIn("Raw opt in", result["inbox"])

    def test_review_cursor_rejects_changed_filters(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)
        vault.append_review(title="Filter one", content="Review me.")
        vault.append_review(title="Filter two", content="Review me too.")

        first_page = vault.list_reviews(status="all", limit=1)
        self.assertIn("next_cursor", first_page, "list_reviews must return a continuation cursor")

        with self.assertRaisesRegex(ValueError, "filter"):
            vault.list_reviews(
                status="unresolved",
                limit=1,
                cursor=first_page["next_cursor"],
            )

    def test_review_cursor_detects_changed_queue_content_with_same_title(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)
        vault.append_review(title="Stable title", content="Original review body.")
        vault.append_review(title="Another title", content="Second review body.")
        first_page = vault.list_reviews(status="all", limit=1)
        self.assertIn("next_cursor", first_page, "list_reviews must return a continuation cursor")
        inbox = root / "reviews" / "inbox.md"
        inbox.write_text(
            inbox.read_text(encoding="utf-8").replace(
                "Original review body.", "Edited review body.", 1
            ),
            encoding="utf-8",
        )

        stale = vault.list_reviews(
            status="all",
            limit=1,
            cursor=first_page["next_cursor"],
        )

        self.assertEqual(stale["items"], [])
        self.assertEqual(stale["status"], "stale_cursor")
        self.assertEqual(stale["next_cursor"], "")

    def test_duplicate_review_id_in_both_files_keeps_one_inbox_identity(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)
        review = vault.append_review(title="Queue identity", content="Inbox version.")
        resolved = root / "reviews" / "resolved.md"
        resolved.write_text(
            "# Resolved Reviews\n\n"
            "## [2026-07-01T00:00:00Z] Different resolved title\n\n"
            f"- Review ID: {review['review_id']}\n"
            "- Resolved by: Owner\n"
            "- Resolution: Done.\n",
            encoding="utf-8",
        )

        queue = vault.list_reviews(status="all", limit=100)

        matching = [item for item in queue["items"] if item["review_id"] == review["review_id"]]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["status"], "unresolved")
        self.assertEqual(matching[0]["title"], "Queue identity")

    def test_review_list_read_waits_for_mutation_lock_without_advancing_generation(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)
        generation = root / ".second-brain-cache" / "wiki-source-generation"
        before = generation.read_bytes() if generation.exists() else None
        started = threading.Event()
        finished = threading.Event()
        result = []

        def read_reviews():
            started.set()
            result.append(vault.list_reviews(status="all"))
            finished.set()

        with vault._mutation_lock():
            worker = threading.Thread(target=read_reviews)
            worker.start()
            self.assertTrue(started.wait(timeout=2))
            self.assertFalse(finished.wait(timeout=0.05))

        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(result), 1)
        after = generation.read_bytes() if generation.exists() else None
        self.assertEqual(after, before)

    def test_concurrent_callbacks_only_mutate_once(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)
        review = vault.append_review(title="Concurrent", content="One action only.")
        barrier = threading.Barrier(3)
        outcomes = []

        def resolve():
            barrier.wait()
            try:
                vault.resolve_review(
                    title="Concurrent",
                    review_id=review["review_id"],
                    resolution="Handled once.",
                )
                outcomes.append("resolved")
            except ValueError:
                outcomes.append("stale")

        threads = [threading.Thread(target=resolve) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(sorted(outcomes), ["resolved", "stale"])

    def test_ingestion_and_resolution_commit_failures_roll_back(self):
        from second_brain_mcp.server import Vault

        class FailingCommitVault(Vault):
            def _git_commit(self, rel_paths, message):
                return {"committed": False, "reason": "injected failure"}

        root = self.make_git_root()
        with self.assertRaisesRegex(RuntimeError, "ingestion commit failed"):
            FailingCommitVault(root, write_enabled=True).ingest_source(
                title="Atomic ingest", content="External evidence."
            )
        self.assertFalse((root / "reviews" / "inbox.md").exists())
        self.assertFalse((root / "raw" / "sources").exists())

        review = Vault(root, write_enabled=True).append_review(
            title="Atomic resolve", content="Needs resolution."
        )
        before = (root / "reviews" / "inbox.md").read_text()
        with self.assertRaisesRegex(RuntimeError, "resolution commit failed"):
            FailingCommitVault(root, write_enabled=True).resolve_review(
                title="Atomic resolve",
                review_id=review["review_id"],
                resolution="Must roll back.",
            )
        self.assertEqual((root / "reviews" / "inbox.md").read_text(), before)
