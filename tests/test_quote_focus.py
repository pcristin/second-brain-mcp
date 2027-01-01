"""A venue in the footer need not be the subject of an answer."""
from pathlib import Path
import tempfile
import unittest

from second_brain_mcp.vault import Vault
from second_brain_mcp.recall_projection import compact_recall, focus_recommendations


GAP = "The wall beside the offices is painted a pale shade of blue. " * 13


class QuoteFocusTests(unittest.TestCase):
    def check_preview(self, query, title, body, expected, *, neighbors=()):
        text = title + "\n" + body
        hit = {"title": title, "snippet": text, "path": "wiki/booth.md",
               "score": .9, "content_sha256": "a" * 64}
        others = [{"title": name, "snippet": name} for name in neighbors]
        result = {"query": query, "recommended_context": [hit, *others],
                  "related_context": [hit], "recent_context": [hit]}
        compact = compact_recall(result)
        focus_recommendations(result)
        self.assertEqual(compact, compact_recall(result))
        self.assertEqual(result["recommended_context"][1:], others)
        self.assertEqual(result["related_context"], [hit])
        self.assertEqual(result["recent_context"], [hit])
        focused = result["recommended_context"][0]
        self.assertEqual(text, hit["snippet"])
        self.assertEqual(text[focused["snippet_start"]:], focused["snippet"])
        self.assertEqual(focused["content_sha256"], hit["content_sha256"])
        self.assertEqual(focused["score"], hit["score"])
        self.assertIn(expected, focused["snippet"][:400])
        self.assertIn(expected, compact["recommended_context"][0]["snippet"][:400])
        return focused

    def test_shared_name_alone_does_not_displace_an_opening_condition(self):
        rule = "After dusk, the last launch only sails if the tide is high."
        hit = self.check_preview("À quelle heure ferme le quai de Moss Inlet ?",
                                 "Evening timetable", rule + " " + GAP + "Filed at Moss Inlet.",
                                 rule, neighbors=["Moss Inlet maps", "Moss Inlet weather"])
        self.assertEqual(hit["snippet_start"], 0)
        self.assertNotIn("snippet_truncated", hit)

    def test_distinctive_title_words_can_locate_a_rule_across_languages(self):
        rule = "Bring the ferry tickets to the blue booth before boarding."
        self.check_preview("¿Dónde se entregan los billetes en Moss Inlet?",
                           "Ferry tickets at Moss Inlet",
                           "Moss Inlet opened last year. " + GAP + rule, rule,
                           neighbors=["Moss Inlet maps", "Moss Inlet weather"])

    def test_variant_near_an_exact_detail_breaks_a_tie_between_sentences(self):
        rule = "Locker reservations close at noon, except for members."
        self.check_preview("What time is the locker reservation cutoff?",
                           "The harbour", "A locker is shown on the map. " + GAP + rule, rule)

    def test_a_readable_plural_can_help_without_matching_partial_identifiers(self):
        rule = "Leave both passes and paper tickets with the guide."
        self.check_preview("Do I leave my ticket with the guide?", "Cabin",
                           "The guide will leave before sunset. " + GAP + rule, rule)

    def test_a_variant_cannot_cross_a_sentence_or_hide_exact_wording(self):
        rule = "Locker reservation forms are in the drawer."
        for ending in ("Locker reservations no longer accepted.",
                       "Locker. Reservations must be made by phone.",
                       "Locker。Reservations must be made by phone."):
            with self.subTest(ending=ending):
                hit = self.check_preview("locker reservation", "Office",
                                         rule + " " + GAP + ending, rule)
                self.assertEqual(hit["snippet_start"], 0)

    def test_an_unrelated_title_must_not_move_a_preview_without_a_query_clue(self):
        rule = "We are returning on Tuesday."
        hit = self.check_preview("Will my flight be cancelled?", "Boat repair",
                                 rule + " " + GAP + "Boat repair kit available.", rule)
        self.assertEqual(hit["snippet_start"], 0)

    def test_citing_title_at_the_end_cannot_outvote_an_opening_answer(self):
        rule = "Swap two stamped cards for a full box before noon."
        for title in ("Orchard booth", "Orchard Booth", "Orchard Booth."):
            with self.subTest(title=title):
                hit = self.check_preview("How do I claim an Orchard booth reward?", title,
                    rule + " " + GAP + "File the receipt under " + title, rule)
                self.assertEqual(hit["snippet_start"], 0)

    def test_a_specific_heading_word_in_the_query_beats_an_unasked_topic(self):
        rule = "A ferry stops at the lower pier only when the wind allows."
        hit = self.check_preview("Where does the ferry depart at Moss Inlet?",
                                 "Moss Inlet ferry tickets",
                                 rule + " " + GAP + "Print your tickets at home.", rule,
                                 neighbors=["Moss Inlet maps", "Moss Inlet weather"])
        self.assertEqual(hit["snippet_start"], 0)

    def test_shared_year_and_title_lookups_still_locate_a_late_answer(self):
        for query, line in (
                ("When did Moss Inlet close in 2025?", "Last open during 2025."),
                ("Moss Inlet", "The shuttle terminates at Moss Inlet.")):
            with self.subTest(query=query):
                self.check_preview(query, "Ferry notices", GAP + line, line,
                                   neighbors=["Moss Inlet 2025", "Moss Inlet calendar 2025"])

    def test_topic_clues_do_not_join_two_sentences_in_another_script(self):
        rule = "Pickup tickets are at the west entrance."
        self.check_preview("Pickup tickets", "Office",
                           "Pickup。Tickets can also be ordered by phone. " + GAP + rule, rule)

    def test_singular_form_still_needs_a_second_clue(self):
        hit = self.check_preview("ticket", "Notices", "Nothing new. " + GAP + "Tickets.",
                                 "Nothing new.")
        self.assertEqual(hit["snippet_start"], 0)

    def test_partial_identifier_even_with_an_anchor_is_not_a_word_form(self):
        rule = "Orders will be split by store."
        for term, other in (("ticket_45", "ticket_45s"),
                            ("148291", "148291s")):
            with self.subTest(term=term):
                query = "orders " + term
                hit = self.check_preview(query, "Receipts", rule + " " + GAP + "Orders " + other, rule)
                self.assertEqual(hit["snippet_start"], 0)

    def test_repeated_heading_topic_is_too_generic_to_move_the_answer(self):
        rule = "The first two boats take bikes."
        hit = self.check_preview("¿Qué barco acepta bicicletas en Moss Inlet?",
                                 "Moss Inlet schedule",
                                 rule + " " + GAP + "Check the schedule at the kiosk.", rule,
                                 neighbors=["Moss Inlet schedule", "Moss Inlet schedule changes"])
        self.assertEqual(hit["snippet_start"], 0)

    def test_a_title_suffix_cannot_cut_a_longer_word_into_a_query_match(self):
        rule = "New entries belong below the last row."
        self.check_preview("entry", "form", rule + " " + GAP + "Entryform", rule)

    def test_folding_and_punctuation_never_shift_unicode_offsets(self):
        rule = "Take both permits to the captain before noon."
        hit = self.check_preview("permit captain", "İskele",
                                 "🧭 İ." + GAP + rule + " " + GAP, rule)
        self.assertGreater(hit["snippet_start"], 0)

    def test_fast_recall_finds_a_late_ticket_condition_from_another_language(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wiki = root / "wiki"
            wiki.mkdir()
            rule = "Show the paper tickets before the ferry boards, except on Fridays."
            (wiki / "tickets.md").write_text(
                "# Ferry tickets at Moss Inlet\n\nMoss Inlet opened last year. " + GAP + rule,
                encoding="utf-8",
            )
            for name in ("picnic", "map", "weather", "station"):
                (wiki / f"{name}.md").write_text(
                    f"# Moss Inlet {name}\n\nTake the south path.", encoding="utf-8")
            vault = Vault(root, openai_enabled=False)
            vault.rebuild_retrieval_index()
            query = "¿Dónde se entregan los billetes en Moss Inlet?"

            def ticket_hit(hits):
                return next(hit for hit in hits if hit["path"] == "wiki/tickets.md")

            raw = ticket_hit(vault.search_wiki(query))["snippets"][0]["text"]
            self.assertNotIn(rule, raw[:400])
            result = vault.recall_context(query, mode="fast", limit=5,
                                          include_recent=False, include_semantic=False)
            hit = ticket_hit(result["recommended_context"])
            self.assertEqual(hit["snippet"], raw[hit["snippet_start"]:])
            self.assertIn(rule, hit["snippet"][:400])
            self.assertIn(rule, ticket_hit(compact_recall(result)["recommended_context"])["snippet"][:400])

    def test_an_anchor_does_not_turn_any_final_s_into_a_plural(self):
        rule = "The reference is on the first shelf."
        for plural, other in (("politics", "politic"), ("series", "serie"),
                              ("species", "specie"), ("glasses", "glasse"),
                              ("analysis", "analysi"), ("business", "busines")):
            for question, mention in ((plural, other), (other, plural)):
                with self.subTest(question=question, mention=mention):
                    hit = self.check_preview("Library " + question, "Library",
                                             rule + " " + GAP + "See " + mention + ".", rule)
                    self.assertEqual(hit["snippet_start"], 0)

    def test_known_count_noun_can_still_match_in_either_direction(self):
        for question, mention in (("invoices", "invoice"), ("invoice", "invoices")):
            with self.subTest(question=question):
                rule = "Retain the " + mention + " for seven years."
                self.check_preview("Archive " + question, "Archive", GAP + rule, rule)

    def test_one_unasked_title_word_cannot_displace_a_literal_clue(self):
        rule = "Take shelter when the weather changes."
        hit = self.check_preview("What weather precautions apply at Moss Inlet?",
                                 "Moss Inlet crossing", rule + " " + GAP + "Use the west crossing today.",
                                 rule, neighbors=["Moss Inlet weather", "Moss Inlet weather log"])
        self.assertEqual(hit["snippet_start"], 0)
