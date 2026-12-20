"""Agent-supplied complete answers use the same policy as generated answers."""

import json
import os
from unittest.mock import patch

from test_luna_answers import LunaAnswerCase

from second_brain_mcp.schema_validation import validate_schema
from second_brain_mcp.tool_contracts import output_schema_for
from second_brain_mcp.tool_registry import build_tool_registry


class CompleteAnswerTests(LunaAnswerCase):
    def verify(self, **overrides):
        args = {
            "query": "When does the gallery open?",
            "evidence_paths": [self.path],
            "claims": [
                {"text": "The gallery opens at noon.", "citation_paths": [self.path]}
            ],
            "complete_answer": True,
        }
        result = build_tool_registry(self.vault)["verify_answer"].invoke(
            {**args, **overrides}
        )
        validate_schema(result, output_schema_for("verify_answer"))
        return result

    def test_explicit_complete_answer_checks_the_submitted_claim_and_all_evidence(self):
        other = "wiki/decisions/extra.md"
        self.write(other, "The gallery is open daily.")
        result = self.verify(evidence_paths=[other, self.path], as_of="2026-11-01")
        self.assertEqual("verified", result["status"])
        self.assertEqual("gpt-6-luna", result["model"])
        self.assertTrue(result["claims"][0]["usable"])
        self.assertNotIn("confidence", result["claims"][0])
        self.assertEqual([self.path], result["claims"][0]["citation_paths"])
        self.assertFalse(self.jev.calls)
        self.assertEqual(1, len(self.calls))
        payload = json.loads(self.calls[0]["input"])
        self.assertEqual([2], payload["cited"])
        self.assertEqual("2026-11-01", payload["requested_as_of"])
        self.assertEqual("The gallery opens at noon.", payload["answer"])
        self.assertEqual(2, len(payload["records"]))
        self.assertNotIn(self.path, self.calls[0]["input"])

    def test_incomplete_and_conflicting_results_do_not_fall_back(self):
        for check in (
            {"coverage": "incomplete"},
            {"agreement": "conflict"},
            {"support": "mismatch"},
        ):
            with patch.dict(self.check, check):
                result = self.verify()
                self.assertEqual("partial", result["status"])
                self.assertFalse(result["claims"])
                self.assertFalse(self.jev.calls)

    def test_input_requires_exactly_one_well_formed_claim(self):
        claim = {"text": "At noon", "citation_paths": [self.path]}
        for claims in (
            [],
            [claim, claim],
            [{"text": "At noon", "citation_paths": ["wiki/new.md"]}],
        ):
            with self.assertRaises(ValueError):
                self.verify(claims=claims)
        self.assertFalse(self.calls + self.jev.calls)

    def test_changed_source_withholds_the_verdict(self):
        self.change = lambda n: self.write(self.path, "Closed")
        result = self.verify()
        self.assertIn("source_changed", result["warnings"])
        self.assertFalse(result["claims"])

    def test_filtered_and_secret_inputs_never_call_providers(self):
        other = "wiki/log.md"
        self.write(other, "Log entry")
        self.assertFalse(self.verify(evidence_paths=[self.path, other])["claims"])
        self.assertFalse(
            self.verify(
                claims=[{"text": "key sk-" + "a" * 32, "citation_paths": [self.path]}]
            )["claims"]
        )
        self.write(self.path, "---\nprivacy: sensitive\n---\nPrivate")
        self.assertFalse(self.verify()["claims"])
        self.assertFalse(self.calls + self.jev.calls)

    def test_outage_still_requires_whole_answer_on_jev(self):
        self.outage = True
        result = self.verify()
        self.assertTrue(result["model"].startswith("jev-"))
        self.assertIn("EVERY part", self.jev.calls[-1][1]["citation_0"]["instructions"])

    def test_legacy_source_check_and_rollback_remain_available(self):
        result = self.verify(complete_answer=False)
        self.assertIn("confidence", result["claims"][0])
        with patch.dict(os.environ, SECOND_BRAIN_ANSWER_PROVIDER="jev"):
            rollback = self.verify()
            self.assertTrue(rollback["model"].startswith("jev-"))
        self.assertFalse(self.calls)
