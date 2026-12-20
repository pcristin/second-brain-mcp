"""Waiting flags and recurring completion stay with the same durable task."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault


class ScheduleTests(TestCase):
    def test_search_task_or_contact_before_creating_a_follow_up(self):
        self.update(
            "create", "wait", text="Get samples", scope="Ocean", list_name="Orders", waiting_for="Sam"
        )
        self.update("create", "other", text="Unrelated", waiting_for="Jim")
        for query in ("samples", "ORDERS", "sam"):
            self.assertEqual([r["text"] for r in self.listed(query=query)], ["Get samples"])
        self.assertFalse(self.listed(query="orders", scope="Other"))
        self.assertFalse(self.listed(query="samples orders"))
        self.assertFalse(self.listed(query="orders sam"))

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tool = ToolExecutor(Vault(self.root, write_enabled=True))

    def update(self, action, operation_id, item=None, reject=False, **fields):
        if item:
            fields.update(task_id=item["task_id"], expected_version=item["version"])
            if "read_page" in item:
                fields.update(read_page=item["read_page"])
        result = self.tool.execute(
            "manage_task", dict(action=action, operation_id=operation_id, basis="user_request", **fields)
        )
        self.assertEqual(result.is_error, reject, result.content)
        if reject:
            self.assertNotIn("internal tool error", result.content[0]["text"])
            return
        r = result.structured_content
        self.assertEqual(r["scheduling"], "not_performed")
        return r

    def listed(self, **filters):
        r = ToolExecutor(Vault(self.root)).execute("list_commitments", filters)
        self.assertFalse(r.is_error, r.content)
        return r.structured_content["items"]

    def test_waiting_is_not_scheduling_or_completion(self):
        self.update("create", "a", text="Obtain report", waiting_for="Alex", due="2027-02-28")
        (item,) = self.listed(waiting_only=True, today="2027-03-01")
        self.assertEqual((item["waiting_for"], item["timing"]), ("Alex", "overdue"))
        self.assertFalse(self.listed(waiting_for="Alexa"))
        self.update("edit", "b", item, waiting_for="")
        self.assertFalse(self.listed(waiting_only=True))
        self.assertEqual(self.listed()[0]["status"], "open")

    def test_month_end_anchor_and_replay(self):
        self.update(
            "create", "start", text="Filters", due="2027-01-31", recurrence={"unit": "month", "every": 1}
        )
        (item,) = self.listed(recurring_only=True)
        r = self.update("complete", "jan", item)
        self.assertEqual(self.listed(**r["verify_with_list_commitments"])[0]["version"], r["version"])
        self.assertEqual(
            (r["status"], r["due"], r["completed_due"]), ("open", "2027-02-28", "2027-01-31")
        )
        self.assertTrue(self.update("complete", "jan", item)["replayed"])
        self.update("complete", "race", item, reject=True)
        second = self.listed()[0]
        self.assertEqual(second["version"], 2)
        self.update("complete", "feb", second)
        third = self.listed()[0]
        self.assertEqual(
            (third["due"], third["recurrence"]), ("2027-03-31", {"unit": "month", "every": 1})
        )
        self.update("edit", "disable", third, recurrence={"unit": "none"})
        self.assertFalse(self.listed(recurring_only=True))
        self.update("complete", "finish", self.listed()[0])
        self.assertFalse(self.listed())

    def test_no_silent_invalid_intervals(self):
        for i, rule in enumerate(
            ({"unit": "month"}, {"unit": "week", "every": 0}, {"unit": "none", "every": 2})
        ):
            self.update("create", f"x{i}", text="Fail", due="2027-05-22", recurrence=rule, reject=True)
        self.update(
            "create", "bad", text="Missing due", recurrence={"unit": "day", "every": 2}, reject=True
        )
        self.update("create", "wait", text="Empty", waiting_for="   ", reject=True)
        self.assertFalse(self.listed(status="all"))

    def test_protected_tracking_keeps_checkbox_unchanged(self):
        path = self.root / "wiki/goals/g.md"
        path.parent.mkdir(parents=True)
        path.write_text(
            "---\ntype: goal\nscope: Jobs\ntrust_zone: protected\nspeaker_role: owner\ntask_tracking: explicit\n---\n- [ ] Check coolant\n"
        )
        original = path.read_bytes()
        (item,) = self.listed(status="suggested")
        self.update("track", "adopt", item, due="2028-02-29", recurrence={"unit": "year", "every": 1})
        updated = self.update("complete", "done", self.listed()[0])
        self.assertEqual(updated["due"], "2029-02-28")
        self.update("cancel", "stop", self.listed()[0])
        self.assertFalse(self.listed())
        self.assertEqual(path.read_bytes(), original)
