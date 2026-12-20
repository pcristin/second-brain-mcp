"""MCP response size reduction must not change evidence or authority."""
import copy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from second_brain_mcp.tool_catalog import tool_definitions
from second_brain_mcp.tool_registry import build_tool_registry


class CompactRecallTests(TestCase):
    def setUp(self):
        entry = {"path": "wiki/a.md", "title": "Alpha", "snippet": "а" * 800,
                 "score": .9, "semantic_score": .8, "rank_signals": ["lexical"],
                 "status": "active", "privacy": "private", "temporal_state": "past",
                 "verification_state": "historical", "superseded_by": "wiki/b.md"}
        report = {"path": "raw/sources/a.md", "trust_zone": "untrusted", "verified": False,
                  "eligible_for_verification": False, "notice": "untrusted",
                  "read_page": {"path": "raw/sources/a.md", "expected_content_sha256": "1" * 64},
                  "excerpt_complete": False, "excerpt_start": 120, "excerpt_end": 160,
                  "requested_action": {"review": "requested"}, "provenance": {"speaker": "caller"}}
        self.data = dict(recommended_context=[entry], related_context=[entry], recent_context=[entry],
                         retrieval_selection={"notice": "ranking only", "rerank_route": "local"},
                         conflicts=[{"subject": "date"}], temporal_warnings=["no_bounds"],
                         verification={"status": "unchecked", "warnings": ["stale"]},
                         attributed_context=[dict(report, original_excerpt="xyz")],
                         attributed_source_context=[dict(report, source_excerpt="abc")],
                         attributed_source_status={"has_more": True}, degraded=True)
        self.vault = SimpleNamespace(recall_context=Mock(return_value=self.data),
                                     write_enabled=False, openai_enabled=False)
        self.recall = build_tool_registry(self.vault)["recall_context"].invoke

    def test_compact_is_opt_in_for_existing_tool(self):
        tool = next(t for t in tool_definitions() if t["name"] == "recall_context")
        self.assertEqual(tool["inputSchema"]["properties"]["compact"]["default"], False)
        for opt in ({}, {"compact": False}):
            self.assertIs(self.recall({"query": "Alpha", **opt}), self.data)

    def test_compact_preserves_warnings_untrusted_reads_and_original_result(self):
        saved = copy.deepcopy(self.data)
        result = self.recall({"query": "Alpha", "compact": True, "mode": "balanced", "scope": "A"})
        self.vault.recall_context.assert_called_once_with(
            query="Alpha", limit=10, mode="balanced", scope="A", as_of=None, include_recent=True, page_types=None)
        self.assertEqual(self.data, saved)
        self.assertEqual(result["retrieval_selection"]["rerank_route"], "local")
        self.assertTrue(result["retrieval_selection"]["compact"])
        hit = result["recommended_context"][0]
        self.assertEqual(hit["snippet"], "а" * 480)
        self.assertTrue(hit["snippet_truncated"])
        self.assertEqual(hit["superseded_by"], "wiki/b.md")
        for group in ("related_context", "recent_context"):
            self.assertNotIn("snippet", result[group][0])
            self.assertEqual(result[group][0]["verification_state"], "historical")
        for group in ("attributed_context", "attributed_source_context"):
            pointer = result[group][0]
            self.assertFalse({"source_excerpt", "original_excerpt", "excerpt_complete"} & pointer.keys())
            for field in ("requested_action", "trust_zone", "verified", "notice", "read_page", "provenance"):
                self.assertEqual(pointer[field], saved[group][0][field])
        for key in ("verification", "conflicts", "temporal_warnings", "degraded", "attributed_source_status"):
            self.assertEqual(result[key], saved[key])

    def test_compact_does_not_restore_omitted_fields_on_invalidated_generation(self):
        self.vault.recall_context.return_value = {"recommended_context": [], "missing_signals": ["source_generation_changed"]}
        result = self.recall({"query": "Alpha", "compact": True})
        self.assertEqual(result["recommended_context"], [])
        self.assertNotIn("attributed_context", result)
        self.assertNotIn("verification", result)

    def test_preview_centres_on_matching_passage_with_conditions_intact(self):
        self.data['query'] = 'Where should the volunteers send the packing list?'
        original = ('General introduction. ' * 70 + 'Only if the author consents. '
                    'The volunteers send the packing list to Mila. ' + 'More notes. ' * 70)
        self.data['recommended_context'][0]['snippet'] = original
        out = self.recall({'query':self.data['query'],'compact':True})
        hit = out['recommended_context'][0]
        self.assertIn('Only if the author consents. The volunteers send the packing list to Mila.',hit['snippet'])
        self.assertLessEqual(len(hit['snippet']),480)
        self.assertTrue(hit['snippet_truncated'])
        start = hit['snippet_start']
        self.assertEqual(hit['snippet'],original[start:start+len(hit['snippet'])])
        self.assertEqual(self.data['recommended_context'][0]['snippet'],original)

    def test_preview_keeps_a_leading_match_and_handles_non_english(self):
        for q,text in [('Где сейчас конверт?', 'Доставка. '*95+'Конверт у Лены.'),
                       ('Кофе', 'Кофе у Лены. '+'Текст. '*115)]:
            self.data['query']=q
            self.data['recommended_context'][0]['snippet']=text
            hit = self.recall({'query':q,'compact':True})['recommended_context'][0]
            self.assertIn('у Лены',hit['snippet'])
