"""Long and protected answer evidence at the server boundary."""

import hashlib
import json
import os
from unittest.mock import patch

from test_luna_answers import LunaAnswerCase

from second_brain_mcp.metrics import METRICS_LOG_REL


class LunaEvidenceTests(LunaAnswerCase):
    def setUp(self):
        super().setUp()
        flags = patch.dict(
            os.environ,
            SECOND_BRAIN_LUNA_LONG_NOTES="1",
            SECOND_BRAIN_LUNA_PERSONAL_GOALS="1",
        )
        flags.start()
        self.addCleanup(flags.stop)
        self.other = "wiki/decisions/extra.md"

    def test_long_unicode_record_is_unchanged_end_to_end(self):
        body = "Начало\n" + "ё" * 27000 + "\nGallery opens at noon."
        self.write(self.path, body)
        result = self.answer()
        self.assertEqual(result["status"], "answered")
        self.assertEqual(len(self.calls), 2)
        for request in self.calls:
            self.assertEqual(
                body, json.loads(request["input"])["records"][0]["preview"]
            )
        self.assertEqual(
            result["citations"][0]["content_sha256"],
            hashlib.sha256(body.encode()).hexdigest(),
        )
        self.assertEqual("Gallery opens at noon.", result["citations"][0]["evidence"])
        self.assertEqual(self.jev.calls, [])

    def test_whole_record_and_bundle_limits_are_in_bytes_and_fail_closed(self):
        self.write(self.path, "Gallery opens at noon.\n" + "ё" * 32000)
        self.assertEqual(
            self.answer()["verification"]["warnings"], ["source_too_large"]
        )
        self.write(self.path, "Gallery opens at noon.\n" + "x" * 50500)
        for n in range(6):
            other = f"wiki/decisions/large-{n}.md"
            self.write(other, "y" * 50500)
            self.items.append({**self.items[0], "path": other})
        a = self.answer()
        self.assertEqual(a["verification"]["warnings"], ["request_too_large"])
        self.assertFalse(a["verification"]["coverage"]["complete"])
        self.assertFalse(self.calls + self.jev.calls)

    def test_secret_at_the_very_end_blocks_every_request(self):
        self.write(
            self.path, "Gallery opens at noon.\n" + "a" * 18000 + "\nsk-" + "b" * 32
        )
        self.assertEqual(self.answer()["status"], "missing_context")
        self.assertFalse(self.calls + self.jev.calls)

    def test_compact_draft_but_full_checker_can_reject_a_hidden_correction(self):
        note = (
            "When does the gallery open? Gallery opens at noon.\n" * 48
            + "w" * 23000
            + "\nMiddle correction. The gallery now opens at one.\n"
            + "x" * 28000
            + "\nLast line."
        )
        other = "Another long record. " + "y" * 52000
        self.write(self.path, note)
        self.write(self.other, other)
        self.items.append({**self.items[0], "path": self.other})
        self.check["agreement"] = "conflict"
        a = self.answer(as_of="2026-11-01")
        self.assertEqual(["conflict"], a["verification"]["warnings"])
        self.assertFalse(a["citations"] or self.jev.calls)
        draft, check = [json.loads(x["input"]) for x in self.calls]
        self.assertEqual("2026-11-01", check["requested_as_of"])
        self.assertEqual([1, 2], [r["index"] for r in draft["records"]])
        self.assertNotIn("Middle correction", draft["records"][0]["preview"])
        self.assertIn("Last line.", draft["records"][0]["preview"])
        self.assertEqual([note, other], [r["preview"] for r in check["records"]])

    def test_complete_long_claim_checks_the_full_source_even_without_draft(self):
        from second_brain_mcp.tool_registry import build_tool_registry

        note = "Gallery opens at noon." + "a" * 54000
        other = "Second note." + "y" * 52000
        self.write(self.path, note)
        self.write(self.other, other)
        result = build_tool_registry(self.vault)["verify_answer"].invoke(
            {
                "query": "When does the gallery open?",
                "evidence_paths": [self.path, self.other],
                "claims": [{"text": "At noon", "citation_paths": [self.path]}],
                "complete_answer": True,
            }
        )
        self.assertEqual(result["status"], "verified")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(
            [note, other],
            [r["preview"] for r in json.loads(self.calls[0]["input"])["records"]],
        )

    def test_late_correction_is_checked_even_when_answer_quotes_the_first_line(self):
        end = "Correction. Gallery opens after lunch."
        self.write(self.path, "Gallery opens at noon.\n" + "abc " * 4000 + end)
        self.check["support"] = "mismatch"
        a = self.answer()
        self.assertEqual(["answer_rejected"], a["verification"]["warnings"])
        self.assertIn(end, self.calls[1]["input"])
        self.assertFalse(a["citations"] or self.jev.calls)

    def test_no_shorter_jev_bundle_on_outage(self):
        self.write(self.path, "Gallery opens at noon.\n" + "b" * 15000)
        self.outage = True
        a = self.answer()
        self.assertEqual(a["status"], "verification_unavailable")
        self.assertFalse(a["citations"] or self.jev.calls)
        self.assertEqual(a["local_review"]["arguments"]["mode"], "fast")

    def test_personal_goal_uses_luna_only_when_enabled(self):
        self.write(
            self.path, "---\ntype: goal\nprivacy: personal\n---\nGallery opens at noon."
        )
        a = self.answer()
        self.assertEqual("answered", a["status"])
        self.assertEqual("gpt-6-luna", a["verification"]["model"])
        self.assertFalse(self.jev.calls)
        self.assertEqual(2, len(self.calls))

    def test_restricted_records_never_go_to_either_provider_even_in_shadow(self):
        self.items.append({**self.items[0], "path": self.other})
        for route in ("luna", "shadow"):
            with patch.dict(os.environ, SECOND_BRAIN_ANSWER_PROVIDER=route):
                for meta in (
                    "type: person",
                    "type: person\ntrust_zone: canonical",
                    "type: goal\ntrust_zone: protected\nprivacy: personal",
                    "type: goal\nprivacy: sensitive",
                    "type: goal\nprivacy: private",
                    "type: goal\nprivacy: personal\nsource_uri: outside",
                    "type: decision\ntrust_zone: protected",
                ):
                    with self.subTest(meta=meta, route=route):
                        self.write(self.other, "---\n" + meta + "\n---\nPrivate note")
                        a = self.answer()
                        self.assertFalse(self.calls + self.jev.calls)
                        self.assertFalse(a["citations"] or a["top_candidate_paths"])
                        self.assertNotIn(self.other, json.dumps(a))
                        self.assertNotIn("Private note", json.dumps(a))

    def test_review_instruction_respects_filters_and_hides_records(self):
        self.write(
            self.path, "---\ntype: decision\nprivacy: sensitive\n---\nSecret note"
        )
        a = self.answer(page_types=["decision"], as_of="2026-01-03")
        self.assertEqual("recall_context", a["local_review"]["tool"])
        self.assertEqual(
            {
                "query": a["query"],
                "mode": "fast",
                "limit": 5,
                "compact": True,
                "include_recent": False,
                "as_of": "2026-01-03",
                "page_types": ["decision"],
            },
            a["local_review"]["arguments"],
        )
        self.assertFalse(self.calls + self.jev.calls)
        log = (self.root / METRICS_LOG_REL).read_text()
        self.assertNotIn("gallery", log.lower())
        self.assertNotIn(self.path, log)
        self.assertNotIn("Secret note", json.dumps(a))
        self.assertFalse(a["top_candidate_paths"])

    def test_embedded_restrictions_and_profile_folders_are_also_local(self):
        for end in ("privacy: sensitive", "trust_zone: protected"):
            self.write(
                self.path,
                "Gallery opens at noon.\n"
                + "word " * 3700
                + "\n---\n"
                + end
                + "\n---\nText",
            )
            self.assertFalse(self.answer()["citations"])
        path = "wiki/people/member.md"
        self.write(path, "---\ntype: decision\n---\nGallery opens at noon.")
        self.items[0]["path"] = path
        self.assertFalse(self.answer()["citations"])
        self.assertEqual(0, len(self.calls) + len(self.jev.calls))

    def test_recovery_keeps_original_taxonomy_and_does_not_emit_paths(self):
        from second_brain_mcp.answer_routing import local_review

        review = local_review(
            "Q",
            tags=["planning"],
            tag_match="or",
            category="work",
            page_types=["decision"],
            as_of="2026-01-01",
        )
        args = review["arguments"]
        for key, value in {
            "tags": ["planning"],
            "tag_match": "or",
            "category": "work",
            "page_types": ["decision"],
            "as_of": "2026-01-01",
        }.items():
            self.assertEqual(value, args[key])
        self.assertFalse(args["include_recent"])
        self.assertTrue(args["compact"])
        self.assertEqual("fast", args["mode"])

    def test_no_change_to_explicit_jev_document_limit(self):
        from second_brain_mcp import read_verification as rv

        self.write(self.path, "a" * 17000)
        self.assertEqual(["source_too_large"], rv.snapshot(self.vault, [self.path])[2])

    def test_named_revision_has_a_scope_check_in_both_calls(self):
        self.vault.answer_context("Which engine did export version R25 use?")
        self.assertIn("successor", self.calls[0]["instructions"])
        self.assertIn("rollback", self.calls[1]["instructions"])
        self.calls.clear()
        self.vault.answer_context("Что изменилось в релизе abc123d?")
        self.assertIn("rollback", self.calls[1]["instructions"])
        self.calls.clear()
        self.answer()
        self.assertNotIn("rollback", self.calls[1]["instructions"])

    def test_recorded_windows_and_local_review_are_aggregate_only(self):
        from second_brain_mcp.traffic_windows import project

        _, _, _, counters = project(
            {
                "event": "answer_provider",
                "local_review": True,
                "windowed": True,
                "personal_goal": True,
                "long_note": True,
                "query": "gallery",
                "input_tokens": 12,
                "reason": "source_excluded",
            }
        )
        for key in ("windowed", "personal_goal", "long_note", "local_review"):
            self.assertEqual(1, counters[key])
        self.assertNotIn("gallery", str(counters))
