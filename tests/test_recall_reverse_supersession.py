"""Reverse-only temporal edges apply even when retrieval matched only the old vocabulary."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from second_brain_mcp.vault import Vault


class ReverseSupersessionTests(TestCase):
    old = "wiki/decisions/a.md"
    new = "wiki/decisions/cobalt.md"

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.write(self.old, "Amber янтарь", "2025-01-01")
        self.vault = Vault(self.root)

    def write(self, path, title, since, *, scope="atlas", extra=""):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"---\ntitle: {title}\ntype: decision\nstatus: active\n"
                          f"scope: {scope}\nvalid_from: {since}\n{extra}---\n"
                          f"# {title}\n\n{title}.\n", encoding="utf-8")

    def states(self, query, **options):
        result = self.vault.recall_context(query, include_recent=False, include_semantic=False,
                                           include_derived_signals=False, **options)
        return {item["path"]: item["temporal_state"] for item in result["recommended_context"]}

    def test_default_and_as_of_follow_a_reverse_only_block_list(self):
        self.write(self.new, "Cobalt", "2025-03-01", extra=f"supersedes:\n  - {self.old}\n")
        for refresh in (True, False):
            for query in ("Amber", "янтарь"):
                with self.subTest(refresh=refresh, query=query):
                    self.assertEqual(self.states(query, refresh_index=refresh), {self.new: "current"})
                    self.assertEqual(self.states(query, as_of="2025-02-28", refresh_index=refresh),
                                     {self.old: "current"})
                    self.assertEqual(self.states(query, as_of="2025-03-01", scope="atlas", refresh_index=refresh),
                                     {self.new: "current"})

    def test_same_bytes_as_a_symlink_cannot_reuse_temporal_authority(self):
        self.write(self.new, "Cobalt", "2025-03-01", extra=f"supersedes: {self.old}\n")
        self.assertEqual(self.states("Amber"), {self.new: "current"})
        page = self.root / self.new
        other = self.root / "outside.md"
        page.rename(other)
        page.symlink_to(other)
        self.assertEqual(self.states("Amber"), {self.old: "current"})
        page.unlink()
        other.rename(page)
        self.assertEqual(self.states("Amber"), {self.new: "current"})

    def test_historical_intent_can_retrieve_the_superseded_state_in_both_languages(self):
        self.write(self.new, "Cobalt", "2025-03-01", extra=f"supersedes: {self.old}\n")
        for query in ("previous Amber", "янтарь раньше"):
            with self.subTest(query=query):
                self.assertEqual(self.states(query).get(self.old), "past")

    def test_traversal_cap_does_not_keep_an_unresolved_predecessor(self):
        self.write(self.new, "Cobalt", "2025-03-01", extra=f"supersedes: {self.old}\n")
        from second_brain_mcp.recall_request import RecallRequest
        from second_brain_mcp.recall_temporal import prepare_temporal_candidates
        paths = [self.old]
        for number in range(63):
            path = f"wiki/decisions/other{number}.md"
            self.write(path, "Unrelated", "2025-01-01")
            paths.append(path)
        temporal = prepare_temporal_candidates(self.vault.recall_ranking.context, paths,
                                               RecallRequest(query="Amber"))
        self.assertIn("supersession_traversal_limit:64", temporal["selection"]["warnings"])
        self.assertNotIn(self.old, [item["path"] for item in temporal["selection"]["current"]])

    def test_history_paraphrases_preserve_time_and_current_queries(self):
        self.write(self.new, "Cobalt", "2025-03-01", extra=f"supersedes: {self.old}\n")
        for query in ("Where did Amber originally run?", "What did Amber use to cost?",
                      "Where did we leave Amber before?", "янтарь до перехода",
                      "прежний цвет янтарь", "Before we switched, who owned Amber?"):
            with self.subTest(query=query):
                self.assertEqual(self.states(query).get(self.old), "past")
                self.assertEqual(self.states(query, as_of="2025-04-01"), {self.new: "current"})
        for query in ("Amber before noon", "янтарь до завтра", "What do we use to ship Amber?"):
            self.assertEqual(self.states(query), {self.new: "current"})

    def test_answer_tool_respects_explicit_date_even_without_verifier(self):
        from second_brain_mcp.tool_executor import ToolExecutor
        self.write(self.new, "Cobalt", "2025-03-01", extra=f"supersedes: {self.old}\n")
        self.vault.rebuild_retrieval_index()
        tool = ToolExecutor(self.vault)
        args = {'query': 'Amber Cobalt', 'as_of':'2025-02-02'}
        r = tool.execute('answer_context',args)
        self.assertFalse(r.is_error)
        self.assertEqual([x['path'] for x in r.structured_content['citations']], [self.old])
        self.assertEqual(r.structured_content['as_of'],args['as_of'])
        self.assertTrue(tool.execute('answer_context',dict(args,as_of='last spring')).is_error)

    def test_expired_successor_does_not_resurrect_its_predecessor(self):
        self.write(self.new, "Cobalt", "2025-03-01",
                   extra=f"valid_until: 2025-04-01\nsupersedes: {self.old}\n")
        self.assertEqual(self.states("Amber", as_of="2025-04-01"), {})
        self.assertEqual(self.states("Amber"), {})
        self.assertEqual(self.states("Amber", as_of="2025-03-31"), {self.new: "current"})

    def test_warm_recall_reuses_the_request_snapshot_and_sees_an_edited_transition(self):
        self.vault.rebuild_retrieval_index()
        self.write(self.new, "Cobalt", "2025-03-01", extra=f"supersedes: {self.old}\n")
        with patch("second_brain_mcp.taxonomy_filters._live_wiki_headers",
                   side_effect=AssertionError("unexpected second wiki scan")):
            self.assertEqual(self.states("Amber"), {self.new: "current"})
            self.write(self.new, "Cobalt", "2025-03-01")
            self.assertEqual(self.states("Amber"), {self.old: "current"})

    def test_unrelated_scope_external_and_retracted_successors_cannot_qualify(self):
        edge = f'supersedes: ["{self.old}"]\n'
        self.write("wiki/other.md", "Zircon", "2025-03-01", scope="other", extra=edge)
        self.write("wiki/sources/report.md", "Ruby", "2025-03-01", extra=edge)
        (self.root / "wiki/alias.md").symlink_to(self.root / "wiki/sources/report.md")
        self.write("wiki/retracted.md", "Opal", "2025-03-01", extra=edge + "retracted_at: 2025-04-01\n")
        for scope in (None, "atlas"):
            with self.subTest(scope=scope):
                self.assertEqual(self.states("Amber", scope=scope), {self.old: "current"})
