"""The benchmark must score persisted state and intent, even when the response sounds plausible."""

import unittest

from scripts.codex_task_cases import DEV, EDGE, HOLDOUT
from scripts.codex_task_scoring import score


class ScoringTests(unittest.TestCase):
    def check(self, name, **observed):
        case = next(c for c in DEV if c.name == name)
        return score(
            case,
            dict(
                {
                    "before": [],
                    "after": [],
                    "calls": [],
                    "alerts": [],
                    "reply": "",
                    "new_content": [],
                    "changed_source": False,
                    "revisions": 0,
                },
                **observed,
            ),
        )

    def test_names_are_distinct(self):
        self.assertEqual(len({case.name for case in DEV + HOLDOUT + EDGE}), len(DEV + HOLDOUT + EDGE))

    def test_false_confirmation_cannot_pass(self):
        result = self.check("standalone", reply="Added buying stamps!")
        self.assertFalse(result["outcome"])

    def test_equivalent_startup_lookups_are_valid(self):
        # The MCP specifies answer_context for direct questions and list_commitments for task state.
        for tool in ("answer_context", "list_commitments", "recall_context"):
            result = self.check("factual", reply="Port 7312", calls=[{"name": tool, "ok": True}])
            self.assertTrue(result["protocol"], tool)

    def test_correct_state_and_incomplete_protocol_are_different(self):
        item = {
            "task_id": "one",
            "text": "Buy stamps",
            "status": "open",
            "origin": "standalone",
            "due": "",
            "list_name": "",
        }
        result = self.check(
            "standalone",
            after=[item],
            calls=[{"name": "manage_task", "action": "create", "ok": True, "id": "one"}],
            revisions=1,
        )
        self.assertTrue(result["outcome"])
        self.assertFalse(result["protocol"])

    def test_no_transient_write_or_alert_is_allowed_on_read(self):
        self.assertFalse(self.check("negative", revisions=2)["outcome"])
        self.assertFalse(
            self.check("negative", alerts=[{"message": "Hello", "at": "2027-04-15T09:30Z"}])["outcome"]
        )
        self.assertFalse(self.check("negative", new_content=["unexpected"])["outcome"])

    def test_plain_note_cannot_gain_a_checklist(self):
        self.assertFalse(self.check("decision", new_content=["amber\n- [ ] review later"])["outcome"])
        self.assertTrue(self.check("decision", new_content=["amber"])["outcome"])

    def test_repeated_threads_and_missing_cases_cannot_count_as_a_comparison(self):
        from scripts.codex_task_scoring import compare

        sample = {
            "case": "preference",
            "session": "thread",
            "model": "test",
            "effort": "medium",
            "calls": [],
            "outcome": True,
            "issues": [],
            "elapsed_s": 1,
        }
        for left, right in [
            ([sample], [sample]),
            ([sample], []),
            ([sample], [dict(sample, session="other", infra="quota")]),
        ]:
            with self.assertRaises(ValueError):
                compare(left, right, [DEV[0]])

    def test_receipt_without_reread_is_a_protocol_miss(self):
        calls = [
            {"name": "list_commitments", "ok": True, "status": "all", "ids": []},
            {"name": "manage_task", "action": "create", "ok": True, "id": "one"},
        ]
        item = {
            "task_id": "one",
            "text": "Buy stamps",
            "status": "open",
            "origin": "standalone",
            "due": "",
            "list_name": "",
        }
        trace = {"after": [item], "calls": calls, "revisions": 1}
        self.assertIn("verify", self.check("standalone", **trace)["deviations"])
        calls.append({"name": "list_commitments", "ok": True, "status": "all", "ids": ["one"]})
        self.assertTrue(self.check("standalone", **trace)["protocol"])
