import sqlite3
import tempfile
import unittest
from pathlib import Path

from second_brain_mcp.memory_lifecycle import MemoryLifecycle
from second_brain_mcp.vault import Vault


PAGE = """---
title: {title}
type: {page_type}
status: active
privacy: personal
created: 2026-01-01
updated: 2026-01-01
trust_zone: {trust_zone}
retention: {retention}
---
# {title}

{body}
"""


class MemoryLifecycleTests(unittest.TestCase):
    def make_root(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        (root / "wiki" / "people").mkdir(parents=True)
        (root / "wiki" / "logs").mkdir(parents=True)
        (root / "wiki" / "people" / "alex.md").write_text(
            PAGE.format(
                title="Alex",
                page_type="person",
                trust_zone="protected",
                retention="permanent",
                body="Alex prefers direct communication.",
            ),
            encoding="utf-8",
        )
        (root / "wiki" / "logs" / "old.md").write_text(
            PAGE.format(
                title="Old Event",
                page_type="log",
                trust_zone="canonical",
                retention="30d",
                body="An old episodic event.",
            ),
            encoding="utf-8",
        )
        lifecycle = MemoryLifecycle(
            root,
            root / ".second-brain-cache" / "retrieval.sqlite3",
        )
        return temp, root, lifecycle

    def test_status_reports_retention_and_expiry_candidates(self):
        temp, _, lifecycle = self.make_root()

        status = lifecycle.status(now="2026-07-19T00:00:00+00:00")

        self.assertEqual(status["retention"]["permanent"], 1)
        self.assertEqual(status["retention"]["30d"], 1)
        self.assertEqual(
            status["expiry_candidates"][0]["path"],
            "wiki/logs/old.md",
        )
        temp.cleanup()

    def test_retract_and_restore_are_reversible(self):
        temp, root, lifecycle = self.make_root()

        retracted = lifecycle.retract(
            "wiki/logs/old.md",
            reason="Incorrect meeting attribution",
            now="2026-07-19T00:00:00+00:00",
        )
        text = (root / "wiki" / "logs" / "old.md").read_text()
        self.assertEqual(retracted["action"], "retracted")
        self.assertIn("status: archived", text)
        self.assertIn("retracted_at:", text)
        self.assertNotIn("Incorrect meeting attribution", text)
        status = lifecycle.status(now="2026-07-20T00:00:00+00:00")
        self.assertEqual(status["retention"]["30d"], 1)
        self.assertEqual(status["expiry_candidates"], [])

        restored = lifecycle.restore(
            "wiki/logs/old.md",
            reason="Attribution verified",
            now="2026-07-20T00:00:00+00:00",
        )
        text = (root / "wiki" / "logs" / "old.md").read_text()
        self.assertEqual(restored["action"], "restored")
        self.assertIn("status: active", text)
        self.assertNotIn("retracted_at:", text)
        status = lifecycle.status(now="2026-07-20T00:00:00+00:00")
        self.assertEqual(status["expiry_candidates"][0]["path"], "wiki/logs/old.md")
        temp.cleanup()

    def test_forget_requires_digest_and_extra_protected_authority(self):
        temp, root, lifecycle = self.make_root()

        preview = lifecycle.forget(
            "wiki/people/alex.md",
            reason="User requested deletion",
        )
        self.assertTrue(preview["requires_confirmation"])
        with self.assertRaisesRegex(ValueError, "protected memory"):
            lifecycle.forget(
                "wiki/people/alex.md",
                reason="User requested deletion",
                confirmation_digest=preview["confirmation_digest"],
            )

        result = lifecycle.forget(
            "wiki/people/alex.md",
            reason="User requested deletion",
            confirmation_digest=preview["confirmation_digest"],
            allow_protected=True,
            now="2026-07-19T00:00:00+00:00",
        )

        self.assertEqual(result["action"], "forgotten")
        self.assertFalse((root / "wiki" / "people" / "alex.md").exists())
        self.assertEqual(lifecycle.status()["tombstones"], 1)
        temp.cleanup()

    def test_confirmed_forget_purges_all_derived_plaintext_and_orphan_entities(self):
        temp, root, _ = self.make_root()
        vault = Vault(root, write_enabled=True)
        vault.rebuild_retrieval_index()

        preview = vault.forget_memory(
            "wiki/people/alex.md",
            reason="Remove every private trace",
        )
        vault.forget_memory(
            "wiki/people/alex.md",
            reason="Remove every private trace",
            confirmation_digest=preview["confirmation_digest"],
            allow_protected=True,
        )

        database = root / ".second-brain-cache" / "retrieval.sqlite3"
        with sqlite3.connect(database) as conn:
            dump = "\n".join(conn.iterdump()).casefold()
            orphan_count = conn.execute(
                """
                SELECT count(*) FROM memory_entities
                WHERE entity_id NOT IN (
                    SELECT source_entity_id FROM memory_edges
                    UNION SELECT target_entity_id FROM memory_edges
                    UNION SELECT entity_id FROM entity_aliases
                )
                """
            ).fetchone()[0]
            event_path = conn.execute(
                """
                SELECT source_path FROM memory_lifecycle_events
                WHERE action = 'forgotten'
                """
            ).fetchone()[0]

        self.assertNotIn("wiki/people/alex.md", dump)
        self.assertNotIn("'alex'", dump)
        self.assertEqual(orphan_count, 0)
        self.assertTrue(event_path.startswith("sha256:"))
        temp.cleanup()

    def test_mcp_forget_audit_stores_only_hashed_path(self):
        import json

        from second_brain_mcp.audit import AUDIT_LOG_REL
        from second_brain_mcp.tool_executor import ToolExecutor

        temp, root, _ = self.make_root()
        executor = ToolExecutor(Vault(root, write_enabled=True))
        path = "wiki/logs/old.md"

        def call(arguments):
            result = executor.execute("forget_memory", arguments)
            self.assertFalse(result.is_error, result)
            return result.structured_content

        preview = call({"path": path, "reason": "User requested deletion"})
        call(
            {
                "path": path,
                "reason": "User requested deletion",
                "confirmation_digest": preview["confirmation_digest"],
            }
        )
        audit_text = (root / AUDIT_LOG_REL).read_text(encoding="utf-8")
        records = [
            json.loads(line)
            for line in audit_text.splitlines()
            if line.strip()
        ]

        self.assertNotIn(path, audit_text)
        self.assertTrue(
            all(
                all(value.startswith("sha256:") for value in record["paths"])
                for record in records
                if record["tool"] == "forget_memory"
            )
        )
        temp.cleanup()

    def test_consolidation_marks_lineage_without_deleting_sources(self):
        temp, root, lifecycle = self.make_root()
        target = root / "wiki" / "concepts" / "profile.md"
        target.parent.mkdir(parents=True)
        target.write_text(
            PAGE.format(
                title="Communication Profile",
                page_type="concept",
                trust_zone="canonical",
                retention="permanent",
                body="Direct communication is preferred.",
            ),
            encoding="utf-8",
        )

        result = lifecycle.mark_consolidated(
            ["wiki/people/alex.md", "wiki/logs/old.md"],
            "wiki/concepts/profile.md",
            now="2026-07-19T00:00:00+00:00",
        )

        self.assertEqual(result["sources_marked"], 2)
        self.assertTrue((root / "wiki" / "people" / "alex.md").exists())
        self.assertIn(
            "consolidated_into: wiki/concepts/profile.md",
            (root / "wiki" / "people" / "alex.md").read_text(),
        )
        self.assertEqual(lifecycle.status()["lifecycle_events"], 2)
        temp.cleanup()

    def test_vault_lifecycle_requires_writes_and_consolidates_sources(self):
        temp, root, _ = self.make_root()
        with self.assertRaisesRegex(ValueError, "write tools are disabled"):
            Vault(root).retract_memory(
                "wiki/logs/old.md",
                reason="Incorrect",
            )
        vault = Vault(root, write_enabled=True)

        # The legacy entry point now obeys the canonical operation protections.
        with self.assertRaisesRegex(ValueError, "protected memories"):
            vault.consolidate_memories(
                ["wiki/people/alex.md", "wiki/logs/old.md"],
                title="Personal Communication Model", page_type="concept",
            )
        temp.cleanup()


if __name__ == "__main__":
    unittest.main()
