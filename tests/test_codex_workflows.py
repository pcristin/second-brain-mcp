"""Exercise all fixture types and scoring before launching any paid sessions."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.eval_codex_tasks import records, seed, snapshot
from scripts.eval_codex_workflows import cases, grade, prepare


class WorkflowBenchmarkTests(TestCase):
    def test_fixture_setup_and_noop_cannot_pass_mutation_tests(self):
        names = set()
        seeds = set()
        for c in cases.DEV + cases.HOLDOUT + cases.EDGE:
            self.assertNotIn(c.name, names)
            names.add(c.name)
            if c.seed in seeds:
                continue
            seeds.add(c.seed)
            with self.subTest(seed=c.seed), TemporaryDirectory() as directory:
                vault = seed(Path(directory), c)
                prepare(vault, c)
                t, _, _ = snapshot(vault)
                trace = {
                    "before": t,
                    "after": t,
                    "old_records": records(vault),
                    "new_records": records(vault),
                    "revisions": 0,
                    "alerts": [],
                    "changed_source": False,
                    "new_content": [],
                    "reply": "done",
                    "calls": [],
                }
                for example in cases.DEV + cases.HOLDOUT + cases.EDGE:
                    if example.seed == c.seed and example.expected:
                        self.assertFalse(grade(example, trace)["outcome"])

    def test_independent_persistence_and_protocol_checks(self):
        case = next(c for c in cases.DEV if c.name == "cue")
        trace = {
            "before": [],
            "after": [],
            "old_records": [],
            "new_records": [cases.CUE],
            "revisions": 0,
            "alerts": [],
            "changed_source": False,
            "new_content": [],
            "reply": "Recorded",
            "calls": [
                {"name": "list_records", "ids": [], "ok": True},
                {"name": "manage_record", "action": "create", "id": "abc", "ok": True},
            ],
        }
        self.assertTrue(grade(case, trace)["outcome"])
        self.assertIn("verify", grade(case, trace)["deviations"])
        trace["calls"].append({"name": "list_records", "ids": ["abc"], "ok": True})
        self.assertTrue(grade(case, trace)["protocol"])
        for extra in (
            {"alerts": [{}]},
            {"new_records": []},
            {"changed_source": True},
            {"revisions": 1},
        ):
            self.assertFalse(grade(case, {**trace, **extra})["outcome"])
