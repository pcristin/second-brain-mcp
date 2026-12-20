"""Portable write evidence with no model, scheduler or real memory access."""

import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from second_brain_mcp import task_store
from second_brain_mcp.mcp_adapter import SERVER_INSTRUCTIONS
from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault


class ReceiptTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "wiki").mkdir()
        self.tool = ToolExecutor(Vault(self.root, write_enabled=True))

    def call(self, tool, **args):
        r = self.tool.execute(tool, args)
        self.assertFalse(r.is_error, r.content)
        return r.structured_content

    def test_misses_and_plain_notes_cannot_confirm_a_reminder(self):
        for required in ("manage_record", "manage_task", "receipt"):
            self.assertIn(required, SERVER_INSTRUCTIONS[:650])
        result = self.call("list_records", kind="reminder")
        self.assertIn("read-only", result["notice"].lower())
        self.assertIn("manage_record", result["notice"])
        self.assertIn("list_commitments", result["notice"])
        self.assertIn("repeat", result["notice"])
        note = self.call(
            "save_memory", page_type="decision", title="Preferences", content="I like to pack lightly."
        )
        self.assertEqual(note["effects"]["topic_reminder"], "not_performed")
        self.assertEqual(note["effects"]["scheduling"], "not_performed")
        self.assertIn("manage_record", note["effects"]["notice"])
        self.assertFalse(self.call("list_records")["items"])

    def test_invalid_fields_give_safe_kind_specific_correction(self):
        for kind in ("decision", "checkpoint", "reminder", "fact", "item", "measurement"):
            args = {
                "kind": kind,
                "name": "DoNotEcho",
                "note": "DoNotEcho",
                "action": "create",
                "operation_id": "x",
            }
            if kind == "decision":
                args["collection"] = "DoNotEcho"
            r = self.tool.execute("manage_record", args)
            self.assertTrue(r.is_error)
            error = r.content[0]["text"]
            self.assertIn(kind, error)
            self.assertIn({"item": "collection", "measurement": "number"}.get(kind, "value"), error)
            self.assertIn("No record saved", error)
            self.assertNotIn("DoNotEcho", error)
        self.assertFalse(self.call("list_records")["items"])

    def test_replay_of_an_earlier_write_identifies_newer_revisions(self):
        for name, fields, action in [
            ("manage_record", {"kind": "reminder", "name": "tent", "value": "Check poles"}, "dismiss"),
            ("manage_task", {"text": "Check poles", "basis": "user_request"}, "complete"),
        ]:
            args = dict(operation_id="first", action="create", **fields)
            created = self.call(name, **args)
            self.assertEqual(created["latest_version"], 1)
            target = (
                {"record_id": created["record"]["record_id"]}
                if name == "manage_record"
                else {"task_id": created["task_id"], "basis": "user_request"}
            )
            self.call(name, **target, action=action, expected_version=1, operation_id="next")
            old = self.call(name, **args)
            self.assertTrue(old["replayed"])
            self.assertEqual(old.get("record", old)["version"], 1)
            self.assertEqual(old["latest_version"], 2)
            self.assertIn("newer", old["notice"])

    def test_a_missing_insert_never_produces_a_success_receipt(self):
        self.call(
            "manage_record", action="create", kind="fact", name="Bag", value="Orange", operation_id="seed"
        )
        for table, name, fields in [
            (
                "personal_events",
                "manage_record",
                {"kind": "reminder", "name": "travel", "value": "Brick"},
            ),
            ("task_events", "manage_task", {"text": "Packing", "basis": "user_request"}),
        ]:
            with sqlite3.connect(self.root / task_store.DB_REL) as db:
                db.execute(
                    f"CREATE TRIGGER skip_{table} BEFORE INSERT ON {table} BEGIN SELECT RAISE(IGNORE); END"
                )
            r = self.tool.execute(name, dict(**fields, action="create", operation_id="silent"))
            self.assertTrue(r.is_error)
            self.assertIn("task_store_unavailable", r.content[0]["text"])
        self.assertEqual(len(self.call("list_records")["items"]), 1)
