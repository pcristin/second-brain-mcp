"""Preserve evidence lost when many signals match the same generic words."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from second_brain_mcp.vault import Vault
from second_brain_mcp.recall_request import RecallRequest


class DirectEvidenceTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "wiki").mkdir()
        self.vault = Vault(self.root)

    def page(self, name, title, body, kind="decision", extra=""):
        path = f"wiki/{name}.md"
        (self.root / path).write_text(
            f"---\ntitle: {title}\ntype: {kind}\nstatus: active\n{extra}---\n# {title}\n\n{body}\n"
        )
        return dict(path=path, title=title, snippet=body)

    def rank(self, query, lexical, semantic, **signals):
        local = dict(allowed_types=set(), lexical=lexical, recent=[], entity=[], type=[], missing_signals=[])
        return self.vault._rank_recall_signals(
            RecallRequest(query), {**local, **signals}, semantic,
        )["recommended_context"]

    def test_semantic_leader_survives_incidental_local_votes(self):
        evidence = self.page("evidence", "Train seats", "Book the quiet carriage.")
        incidental = self.page("incidental", "Где купить", "Где купить продукты.")
        semantic = [dict(evidence, score=.63), dict(incidental, score=.18)]
        rows = self.rank("Где купить билет на поезд?", [dict(incidental, score=1)], semantic,
                         entity=[incidental], graph=[incidental], recent=[incidental])
        self.assertEqual(rows[0]["path"], evidence["path"])

    def test_exact_number_beats_repeated_generic_title(self):
        desired = self.page("only", "Orchid PR 7834", "Ready.")
        wrong = self.page("other", "Orchid PR 17834 ready for review", "Ready for review.")
        rows = self.rank("Which Orchid PR 7834 was ready for review?",
                         [dict(wrong, score=12), dict(desired, score=10)], [], entity=[wrong])
        self.assertEqual(rows[0]["path"], desired["path"])

    def test_event_can_outrank_unrelated_decision_while_index_stays_demoted(self):
        event = self.page("event", "Solar installation", "Solar inspection signed.", "log")
        index = self.page("log", "Activity stream", "Solar", "log")
        generic = self.page("policy", "Lighting", "Switch off lights.")
        rows = self.vault._rank_semantic_results(
            [dict(event, score=.88), dict(index, score=.91), dict(generic, score=.59)],
            "solar", 3,
        )
        self.assertEqual([r['path'] for r in rows], [event["path"], generic["path"], index["path"]])

    def test_benchmark_writes_do_not_displace_real_findings(self):
        actual = self.page("result", "Indexing diagnosis", "Balanced recall measured.", "log")
        probe = self.page("probe", "Synthetic balanced recall SLO probe 20260101", "Test.", "log")
        rows = self.rank("Balanced recall SLO", [dict(probe, score=7), dict(actual, score=6)], [])
        self.assertEqual(rows[0]["path"], actual["path"])
        rows = self.rank("Synthetic balanced recall SLO probe", [dict(probe, score=7), dict(actual, score=6)], [])
        self.assertEqual(rows[0]["path"], probe["path"])

    def test_strong_score_never_revives_removed_evidence(self):
        e = self.page("old", "Orchid PR 7834", "Withdrawn.", extra="retracted_at: 2026-02-21\n")
        self.assertEqual(self.rank("Orchid 7834", [dict(e, score=10)], [dict(e, score=.98)]), [])

    def test_unmatched_opaque_lookup_does_not_invent_an_identifier_from_nearby_vectors(self):
        note = self.page("order", "Invoice 8871", "Order ZT33BL20 was dispatched.")
        for token in ("ABQ18772", "Счёт34591"):
            for score in (.16, .22):
                self.assertEqual(self.rank(token, [], [dict(note, score=score)]), [])
        self.assertTrue(self.rank("ZT33BL20", [dict(note, score=4)], [dict(note, score=.2)]))
        self.assertTrue(self.rank("где заказ", [], [dict(note, score=.23)]))
        self.assertTrue(self.rank("ABQ18772", [], [dict(note, score=.71)]))
