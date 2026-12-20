"""Central MCP rules for keeping ordinary notes separate from active to-do lists."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from second_brain_mcp.commitments import with_hint
from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault


class TaskPolicyTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.tool = ToolExecutor(Vault(self.root, write_enabled=True))
        self.note = self.root / "wiki/decisions/options.md"
        self.note.parent.mkdir(parents=True)
        self.note.write_text(
            "---\ntitle: Alternatives\nscope: crew\ntype: decision\nspeaker_role: owner\n"
            "status: active\nprivacy: personal\n---\n"
            "Friday is the planned deployment day.\n- [ ] Run the installer\n"
            "I need to check the weather.\nTODO: Call Jane\n"
            "> - [ ] Forward a message\n~~~\n- [ ] Ignore this sample\n~~~\n"
        )

    def call(self, name, **args):
        result = self.tool.execute(name, args)
        self.assertFalse(result.is_error, result.content)
        return result.structured_content

    def items(self, **kwargs):
        return self.call("list_commitments", today="2026-12-17", **kwargs)["items"]

    def test_default_notes_and_embedded_examples_create_no_open_work(self):
        self.assertEqual(self.items(), [])
        proposed = self.items(status="suggested")
        self.assertEqual(len(proposed), 3)
        self.assertTrue(all(t["status"] == "suggested" for t in proposed))
        self.assertFalse((self.root / ".second-brain-state/tasks.sqlite3").exists())
        receipt = {"commit": {"committed": True}, "path": "wiki/decisions/options.md"}
        self.assertEqual(
            with_hint(receipt, {"content": "Friday is the planned deployment day."}), receipt
        )
        hint = with_hint(receipt, {"content": "TODO: Call Jane", "page_type": "decision"})[
            "commitment_hint"
        ]
        self.assertIn("No task was created", hint["notice"])
        self.assertIn("list_commitments", hint["notice"])

    def test_only_explicit_tracking_promotes_a_specific_suggestion(self):
        original = self.note.read_bytes()
        proposal = self.items(status="suggested")[0]
        duplicate = self.tool.execute(
            "manage_task",
            {
                "action": "create",
                "operation_id": "wrong",
                "basis": "user_request",
                "text": "Run the installer",
                "read_page": proposal["read_page"],
                "list_name": "Launch",
            },
        )
        self.assertTrue(duplicate.is_error)
        self.assertIn("track", duplicate.content[0]["text"])
        args = {
            "task_id": proposal["task_id"],
            "read_page": proposal["read_page"],
            "expected_version": 0,
            "operation_id": "req-123",
            "basis": "user_request",
        }
        for action, basis in [
            ("complete", "verified_completion"),
            ("cancel", "user_request"),
            ("edit", "user_request"),
            ("track", "verified_completion"),
        ]:
            result = self.tool.execute("manage_task", dict(args, action=action, basis=basis))
            self.assertTrue(result.is_error)
            self.assertNotIn("internal tool error", str(result.content))
        self.assertFalse(self.items())
        tracking = dict(args, action="track", due="2026-12-18", list_name="Launch")
        added = self.call("manage_task", **tracking)
        self.assertEqual(added["status"], "open")
        self.assertTrue(self.call("manage_task", **tracking)["replayed"])
        (task,) = self.items(list_name="Launch")
        self.assertEqual(task["task_id"], proposal["task_id"])
        self.assertEqual(task["due"], "2026-12-18")
        self.assertEqual(len(self.items(status="suggested")), 2)
        self.call(
            "manage_task", **dict(args, action="complete", expected_version=1, operation_id="finish")
        )
        self.assertEqual(self.items(), [])
        self.assertEqual(len(self.items(status="suggested")), 2)
        self.assertEqual(len(self.items(status="done")), 1)
        self.assertEqual(self.note.read_bytes(), original)

    def test_atomic_duplicate_guard_even_for_distinct_agent_operations(self):
        args = {"action": "create", "basis": "user_request", "scope": "crew", "list_name": "June"}

        def attempt(data):
            op, text = data
            return ToolExecutor(Vault(self.root, write_enabled=True)).execute(
                "manage_task", dict(args, text=text, operation_id=op)
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, [("a", "Call Jane"), ("b", "call   jane")]))
        self.assertEqual(sum(r.is_error for r in results), 1)
        self.assertIn("duplicate", next(r.content[0]["text"] for r in results if r.is_error))
        self.assertEqual(len(self.items()), 1)
        self.call("manage_task", **dict(args, operation_id="c", list_name="July", text="Call Jane"))
        self.assertEqual(len(self.items()), 2)
        self.call("manage_task", **dict(args, operation_id="d", text="Call Mike"))
        item = next(t for t in self.items() if t["text"] == "Call Mike")
        result = self.tool.execute(
            "manage_task",
            {
                "task_id": item["task_id"],
                "expected_version": item["version"],
                "action": "edit",
                "text": "CALL JANE",
                "basis": "user_request",
                "operation_id": "rename",
            },
        )
        self.assertTrue(result.is_error)
        self.assertIn("duplicate", result.content[0]["text"])

    def test_agent_cannot_duplicate_an_active_goal_checkbox_with_an_attachment(self):
        goal = self.root / "wiki/goals/launch.md"
        goal.parent.mkdir()
        goal.write_text(
            "---\ntitle: Launch\ntype: goal\ntrust_zone: protected\nscope: crew\n"
            "speaker_role: owner\n---\n- [ ] Run the installer"
        )
        (item,) = self.items()
        for action in ("create", "track"):
            args = (
                {"text": "Run the installer"}
                if action == "create"
                else {"task_id": item["task_id"], "expected_version": item["version"]}
            )
            r = self.tool.execute(
                "manage_task",
                dict(
                    action=action,
                    operation_id="other",
                    basis="user_request",
                    read_page=item["read_page"],
                    **args,
                ),
            )
            self.assertTrue(r.is_error)
        self.assertEqual(self.items(), [item])
