"""Read-only answer routes at the Vault boundary, with only search and network stubbed."""

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

from triage_test_support import GitVaultTestCase
from test_read_verification import ChoiceClient
from second_brain_mcp import reasoning_eval_transport as transport
from second_brain_mcp.metrics import METRICS_LOG_REL
from second_brain_mcp.schema_validation import validate_schema
from second_brain_mcp.tool_contracts import output_schema_for
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault import Vault


class LunaAnswerCase(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(
            os.environ,
            {
                "SECOND_BRAIN_JEV_READ_VERIFICATION": "1",
                "SECOND_BRAIN_ANSWER_PROVIDER": "luna",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.jev = ChoiceClient()
        self.vault = Vault(
            self.root,
            openai_enabled=True,
            openai_client=SimpleNamespace(api_key="fixture"),
            triage_config=TriageConfig(enabled=True),
            typesafe_client=self.jev,
        )
        self.path = "wiki/decisions/ice.md"
        self.write(
            self.path,
            "---\ntype: decision\ntitle: Gallery\nprivacy: personal\n---\nGallery opens   at noon.\n",
        )
        self.items = [
            dict(
                path=self.path,
                title="Gallery",
                rank_signals=["lexical"],
                snippet="Gallery opens at noon.",
            )
        ]
        search = patch.object(
            Vault,
            "recall_context",
            return_value=dict(
                mode="lexical_only",
                recommended_context=self.items,
                related_context=[],
                missing_signals=[],
            ),
        )
        search.start()
        self.addCleanup(search.stop)
        self.draft = dict(
            decision="answer",
            claim="The gallery opens at noon.",
            text="noon",
            evidence=[dict(index=1, quote="Gallery opens at noon.")],
        )
        self.check = dict(
            agreement="consistent", support="supported", coverage="complete"
        )
        self.calls = []
        self.change = None
        self.outage = False
        remote = patch.object(transport, "send", self.send)
        remote.start()
        self.addCleanup(remote.stop)

    def send(self, payload, key, *, timeout_seconds):
        self.calls.append(payload)
        if self.change:
            self.change(len(self.calls))
        if self.outage:
            return dict(failure="http_503", result=None)
        value = self.draft if payload["reasoning"]["effort"] == "none" else self.check
        return dict(
            failure="",
            result=dict(
                status="completed",
                model="gpt-6-luna",
                output=[
                    dict(
                        type="message",
                        content=[dict(type="output_text", text=json.dumps(value))],
                    )
                ],
                usage=dict(input_tokens=100, output_tokens=10),
            ),
        )

    def answer(self, **kwargs):
        result = self.vault.answer_context("When does the gallery open?", **kwargs)
        validate_schema(result, output_schema_for("answer_context"))
        return result


class LunaAnswerTests(LunaAnswerCase):
    def test_returns_only_verified_claim_and_literal_span(self):
        result = self.answer(as_of="2026-10-03")
        self.assertEqual("The gallery opens at noon.", result["answer"])
        self.assertEqual("Gallery opens   at noon.", result["citations"][0]["evidence"])
        self.assertEqual("gpt-6-luna", result["verification"]["model"])
        self.assertTrue(result["verification"]["claims"][0]["usable"])
        self.assertNotIn("confidence", result["verification"]["claims"][0])
        self.assertEqual([], self.jev.calls)
        self.assertEqual(
            ["none", "medium"], [p["reasoning"]["effort"] for p in self.calls]
        )
        for p in self.calls:
            self.assertIs(p["store"], False)
            self.assertIn("2026-10-03", p["input"])
            self.assertNotIn(self.path, p["input"])
        self.assertEqual(result["answer"], json.loads(self.calls[1]["input"])["answer"])

    def test_two_sources_remain_in_both_checks(self):
        self.write("wiki/decisions/hall.md", "Visitor entrance is Hall Z.")
        self.items.append(dict(self.items[0], path="wiki/decisions/hall.md"))
        self.draft["evidence"].append(dict(index=2, quote="entrance is Hall Z"))
        self.draft["claim"] = "The gallery opens at noon in Hall Z."
        a = self.answer()
        self.assertEqual(
            [self.path, "wiki/decisions/hall.md"], [c["path"] for c in a["citations"]]
        )
        self.assertEqual(
            [2, 2], [len(json.loads(p["input"])["records"]) for p in self.calls]
        )

    def test_one_source_limit_never_truncates_essential_citations(self):
        self.write("wiki/decisions/other.md", "The exhibit is closed.")
        self.items.append(dict(self.items[0], path="wiki/decisions/other.md"))
        self.draft["evidence"].append(dict(index=2, quote="The exhibit is closed."))
        self.assertEqual("missing_context", self.answer(limit=1)["status"])
        self.assertFalse(self.jev.calls)

    def test_no_retry_after_rejection_or_bad_anchor(self):
        for verdict in (False, "yes", 1):
            self.check = {"accept": verdict}
            self.assertEqual("missing_context", self.answer()["status"])
        self.check = dict(
            agreement="consistent", support="supported", coverage="complete"
        )
        for spans in (
            [dict(index=1, quote="Gallery opens at five.")],
            [dict(index=0, quote="Gallery")],
            [],
            self.draft["evidence"] * 2,
        ):
            self.draft["evidence"] = spans
            a = self.answer()
            self.assertFalse(a["citations"])
            self.assertNotIn("noon", a["answer"])
        self.assertFalse(self.jev.calls)

    def test_unknown_and_conflict_are_not_outages(self):
        for status in ("unknown", "conflict"):
            self.draft = dict(decision=status, claim="", text="", evidence=[])
            result = self.answer()
            self.assertEqual("missing_context", result["status"])
            self.assertEqual([self.path], result["top_candidate_paths"])
            self.assertFalse(result["citations"])
        self.assertFalse(self.jev.calls)

    def test_ambiguous_source_wrong_condition_and_partial_answer_each_veto(self):
        for dimensions in (
            dict(agreement="conflict"),
            dict(agreement="uncertain"),
            dict(support="mismatch"),
            dict(support="uncertain"),
            dict(coverage="incomplete"),
        ):
            self.check = {
                **dict(
                    agreement="consistent", support="supported", coverage="complete"
                ),
                **dimensions,
            }
            a = self.answer()
            self.assertEqual("missing_context", a["status"])
            self.assertNotIn("noon", a["answer"])
            self.assertFalse(a["verification"]["claims"])
        self.assertFalse(self.jev.calls)

    def test_transport_failure_on_second_call_discards_unchecked_claim(self):
        self.draft["claim"] = "A model-generated detail that must never be shown."
        self.change = lambda n: setattr(self, "outage", n == 2)
        a = self.answer()
        self.assertEqual("jev-1.13.0", a["verification"]["model"])
        self.assertNotIn("model-generated", json.dumps(a))
        self.assertEqual("answered", a["status"])

    def test_changes_during_either_request_prevent_publication(self):
        for phase in (1, 2):
            self.calls.clear()
            self.write(self.path, "Gallery opens at noon.")
            self.change = lambda n: (
                self.write(self.path, "Changed.") if n == phase else None
            )
            result = self.answer()
            self.assertEqual([], result["citations"])
            self.assertEqual([], result["top_candidate_paths"])
            self.assertIn("source_changed", result["verification"]["warnings"])
            self.assertEqual(phase, len(self.calls))
        self.assertFalse(self.jev.calls)

    def test_incomplete_or_protected_evidence_never_leaves_vault(self):
        self.items.append(dict(self.items[0], path="wiki/other.md"))
        for raw in (
            "x" * 12100,
            "---\nprivacy: sensitive\n---\nPersonal",
            "---\ntype: person\n---\nPrivate",
            "---\ntrust_zone: external\n---\nOther",
            "---\nretracted_at: 2026-10-01\n---\nOther",
        ):
            self.write("wiki/other.md", raw)
            self.assertEqual("missing_context", self.answer()["status"])
        self.assertEqual([], self.calls)
        self.assertEqual([], self.jev.calls)

    def test_checker_conflict_reports_a_specific_signal_without_draft_text(self):
        self.check["agreement"] = "conflict"
        a = self.answer()
        self.assertEqual(["conflict"], a["verification"]["warnings"])
        self.assertEqual([self.path], a["top_candidate_paths"])
        self.assertFalse(a["citations"])
        self.assertNotIn("noon", json.dumps(a))

    def test_excluded_competitor_never_surfaces_a_partial_candidate_set(self):
        self.items.append(dict(self.items[0], path="wiki/hidden.md"))
        self.write("wiki/hidden.md", "---\nprivacy: sensitive\n---\nGallery closed.")
        a = self.answer()
        self.assertFalse(a["top_candidate_paths"])
        self.assertFalse(a["verification"]["coverage"]["complete"])
        self.assertFalse(self.calls)

    def test_transport_failure_uses_complete_jev_answer(self):
        self.outage = True
        a = self.answer()
        self.assertEqual("answered", a["status"])
        self.assertEqual("jev-1.13.0", a["verification"]["model"])
        self.assertIn("luna_unavailable", a["verification"]["warnings"])
        self.assertIn("EVERY part", self.jev.calls[-1][1]["citation_0"]["instructions"])
        self.assertEqual("Gallery opens   at noon.", a["citations"][0]["evidence"])

    def test_protected_goal_keeps_original_jev_route_without_luna(self):
        self.write(
            self.path, "---\ntype: goal\nprivacy: personal\n---\nGallery opens at noon."
        )
        r = self.answer()
        self.assertEqual("answered", r["status"])
        self.assertFalse(self.calls)
        self.assertEqual("jev-1.13.0", r["verification"]["model"])
        self.assertNotIn("luna_unavailable", r["verification"]["warnings"])
        self.assertIn("EVERY part", self.jev.calls[-1][1]["citation_0"]["instructions"])
        self.jev.calls.clear()
        self.write(
            self.path,
            "---\ntype: goal\nprivacy: sensitive\n---\nGallery opens at noon.",
        )
        self.assertEqual("missing_context", self.answer()["status"])
        self.assertEqual([], self.calls + self.jev.calls)

    def test_as_of_target_and_filters_survive_shadow_selection(self):
        a = self.answer(page_types=["project"], as_of="2026-07-02")
        self.assertEqual("missing_context", a["status"])
        self.assertFalse(self.calls + self.jev.calls)

    def test_filtered_recall_does_not_leak_when_metadata_changes(self):
        a = self.answer(category="recipes")
        self.assertEqual("missing_context", a["status"])
        self.assertFalse(self.calls + self.jev.calls)

    def test_shadow_cannot_disclose_stale_incumbent_on_change(self):
        self.change = lambda n: self.write(self.path, "The time changed.")
        with patch.dict(os.environ, SECOND_BRAIN_ANSWER_PROVIDER="shadow"):
            a = self.answer()
        self.assertFalse(a["citations"])
        self.assertNotIn("noon", json.dumps(a))

    def test_luna_cannot_send_key_or_oversized_bundle(self):
        for i in range(4):
            name = f"wiki/large-{i}.md"
            self.items.append(dict(self.items[0], path=name))
            self.write(name, "record " + str(i) + " " + "A" * 11800)
        self.assertEqual("missing_context", self.answer()["status"])
        del self.items[1:]
        self.write(self.path, "test material " + ("sk-" + "a" * 32))
        self.assertEqual("missing_context", self.answer()["status"])
        self.assertFalse(self.calls + self.jev.calls)

    def test_task_slug_is_not_a_key_but_standalone_key_shapes_stay_private(self):
        label = "task-deployment-overlapping-writes-20261213"
        self.write(self.path, "Gallery opens at noon.\nSee " + label)
        self.assertEqual("answered", self.answer()["status"])
        self.calls.clear()
        for prefix in ("token: ", "Bearer ", "/", '"'):
            self.write(self.path, prefix + "sk-" + "a_b-" * 12)
            self.assertEqual("missing_context", self.answer()["status"])
        self.assertFalse(self.calls + self.jev.calls)

    def test_capability_names_primary_and_fallback_and_respects_disabled_jev(self):
        from second_brain_mcp.capabilities import capability_status

        info = capability_status(self.vault)["answer_context"]
        self.assertEqual("luna", info["route"])
        self.assertEqual("gpt-6-luna", info["primary"])
        self.assertEqual("jev-1.13.0", info["fallback"])
        with patch.dict(os.environ, SECOND_BRAIN_JEV_READ_VERIFICATION="0"):
            self.assertIsNone(
                capability_status(self.vault)["answer_context"]["fallback"]
            )

    def test_tiny_numeric_substrings_do_not_prove_a_different_quantity(self):
        self.write(self.path, "Gallery opens at 15:30.")
        self.draft.update(
            claim="It opens at 5:30.",
            text="5:30",
            evidence=[dict(index=1, quote="5:30")],
        )
        self.assertEqual("missing_context", self.answer()["status"])
        self.assertFalse(self.jev.calls)

    def test_rejected_complete_jev_check_cannot_return_a_partial_answer(self):
        self.outage = True
        respond = self.jev.evaluate

        def partial(state, questions):
            a = respond(state, questions)
            if "EVERY part" in questions["citation_0"]["instructions"]:
                a["answers"]["citation_0"].update(
                    choice="irrelevant",
                    probabilities={
                        k: float(k == "irrelevant")
                        for k in questions["citation_0"]["criteria"]
                    },
                )
            return a

        self.jev.evaluate = partial
        self.assertEqual("missing_context", self.answer()["status"])

    def test_shadow_returns_current_answer_and_only_logs_aggregate_outcomes(self):
        with patch.dict(os.environ, SECOND_BRAIN_ANSWER_PROVIDER="shadow"):
            result = self.answer()
        self.assertEqual("jev-1.13.0", result["verification"]["model"])
        self.assertEqual(2, len(self.calls))
        log = (self.root / METRICS_LOG_REL).read_text()
        rows = [
            json.loads(x)
            for x in log.splitlines()
            if json.loads(x)["event"] == "answer_provider"
        ]
        self.assertEqual("shadow", rows[-1]["route"])
        self.assertEqual("answered", rows[-1]["luna_status"])
        self.assertEqual("answered", rows[-1]["jev_status"])
        self.assertNotIn("gallery", json.dumps(rows).lower())
        self.assertNotIn(self.path, json.dumps(rows))

    def test_rollback_and_shadow_outage_keep_jev(self):
        with patch.dict(os.environ, SECOND_BRAIN_ANSWER_PROVIDER="jev"):
            self.assertEqual("answered", self.answer()["status"])
        self.assertFalse(self.calls)
        self.outage = True
        with patch.dict(os.environ, SECOND_BRAIN_ANSWER_PROVIDER="shadow"):
            self.assertEqual("answered", self.answer()["status"])
        self.assertEqual(1, len(self.calls))

    def test_unavailable_providers_never_enable_unverified_synthesis(self):
        self.outage = True
        with patch.dict(os.environ, SECOND_BRAIN_JEV_READ_VERIFICATION="0"):
            self.assertEqual("verification_unavailable", self.answer()["status"])
        self.assertFalse(self.jev.calls)

    def test_tool_metrics_do_not_count_luna_as_jev_judgments(self):
        from second_brain_mcp.tool_executor import ToolExecutor

        r = ToolExecutor(self.vault).execute(
            "answer_context", {"query": "When does the gallery open?"}
        )
        self.assertFalse(r.is_error)
        events = [
            json.loads(s)["event"]
            for s in (self.root / METRICS_LOG_REL).read_text().splitlines()
        ]
        self.assertIn("answer_provider", events)
        self.assertNotIn("jev_judgment", events)
