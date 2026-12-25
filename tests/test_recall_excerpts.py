"""Recall should put the passage addressing the question within reach of short readers."""

import tempfile
import unittest
from pathlib import Path

from second_brain_mcp.recall_projection import compact_recall, focus_recommendations
from second_brain_mcp.vault import Vault


class RecallExcerptTests(unittest.TestCase):
    def test_fast_recall_shows_late_rule_and_condition_without_changing_indexed_match(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            page = root / "wiki" / "plan.md"
            page.parent.mkdir()
            rule = "Only if the guide signs first. Leave the compass in the blue locker."
            page.write_text(
                "# Bracken trail\n\n" + "A map hangs inside the shelter. " * 22
                + rule + " Other equipment stays here." * 25,
                encoding="utf-8",
            )
            vault = Vault(root, openai_enabled=False)
            vault.rebuild_retrieval_index()
            query = "Where should I leave the compass on Bracken trail?"
            original = vault.search_wiki(query)[0]["snippets"][0]["text"]
            self.assertNotIn(rule, original[:400])

            result = vault.recall_context(query, limit=5, include_recent=False, include_semantic=False)
            hit = result["recommended_context"][0]
            self.assertIn(rule, hit["snippet"][:400])
            self.assertEqual(hit["path"], "wiki/plan.md")
            self.assertTrue(hit["snippet_truncated"])
            self.assertEqual(hit["snippet"], original[hit["snippet_start"]:])
            self.assertEqual(vault.search_wiki(query)[0]["snippets"][0]["text"], original)

            preview = compact_recall(result)["recommended_context"][0]
            self.assertEqual(preview["snippet_start"], hit["snippet_start"])
            self.assertEqual(preview["snippet"], hit["snippet"][:480])

    def test_title_and_repeated_word_do_not_outvote_a_specific_passage(self):
        title = "Birch Point autumn boat maintenance"
        rule = "Only once the seams are cool. Dry the sail flat. Never hang it in direct sun."
        text = title + "\n" + "Boat log. " * 67 + rule
        hit = {"title": title, "snippet": text, "path": "wiki/a.md", "score": 0.12}
        result = {"query": title + " — how do we dry the sail?",
                  "recommended_context": [hit], "recent_context": [hit]}
        focus_recommendations(result)
        focused = result["recommended_context"][0]
        self.assertIn(rule, focused["snippet"][:400])
        self.assertEqual(focused["score"], 0.12)
        self.assertEqual(result["recent_context"][0]["snippet"], text)
        self.assertEqual(text[focused["snippet_start"]:], focused["snippet"])

    def test_repeated_chunk_headings_cannot_hide_the_opening_answer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            page = root / "wiki" / "boat.md"
            page.parent.mkdir()
            rule = "It sails at sunrise, except in heavy fog."
            page.write_text(
                "# Crescent ferry\n\n" + rule + " A log is kept on the bridge." * 220,
                encoding="utf-8",
            )
            vault = Vault(root, openai_enabled=False)
            vault.rebuild_retrieval_index()
            query = "When does the Crescent ferry leave?"
            original = vault.search_wiki(query)[0]["snippets"][0]["text"]
            self.assertGreaterEqual(original.splitlines().count("Crescent ferry"), 2)
            self.assertIn(rule, original[:400])
            result = vault.recall_context(query, include_recent=False, include_semantic=False)
            for view in (result, compact_recall(result)):
                hit = view["recommended_context"][0]
                self.assertIn(rule, hit["snippet"][:400])
                self.assertEqual(hit.get("snippet_start", 0), 0)

    def test_short_reader_sees_a_rule_at_the_very_end_of_a_single_preview(self):
        rule = "Ключ от склада выдаёт только дежурный."
        text = "🧭 Склад. " + "Будни. " * 57 + rule
        self.assertTrue(400 < len(text) < 480)
        hit = {"title": "Склад", "snippet": text}
        result = {"query": "Кто выдаёт ключ от склада?", "recommended_context": [hit]}
        focus_recommendations(result)
        focused = result["recommended_context"][0]
        self.assertIn(rule, focused["snippet"][:400])
        start = focused["snippet_start"]
        self.assertGreater(start, 0)
        self.assertTrue(text[start - 1].isspace())
        self.assertEqual(focused["snippet"], text[start:])

    def test_unrelated_or_equally_good_later_text_keeps_the_opening(self):
        first = "Store the canvas in the round tin."
        for query, last in (
            ("", first),
            ("can", "The American table is ready."),
            ("canvas tin", "Store the canvas in the square tin."),
            ("canvas tin", "Canvas. " * 50),
        ):
            with self.subTest(query=query, last=last[:20]):
                text = first + " Paperwork." * 80 + " " + last
                result = {"query": query, "recommended_context": [{"snippet": text}]}
                focus_recommendations(result)
                hit = result["recommended_context"][0]
                self.assertEqual(hit["snippet"], text)
                self.assertEqual(hit.get("snippet_start", 0), 0)
                self.assertNotIn("snippet_truncated", hit)

    def test_selected_opening_records_zero_without_claiming_text_was_omitted(self):
        text = "Clock repair begins at nine. " + "A side door is open. " * 33
        result = {"query": "clock repair", "recommended_context": [{"snippet": text}]}
        focus_recommendations(result)
        hit = result["recommended_context"][0]
        self.assertEqual(hit["snippet_start"], 0)
        self.assertNotIn("snippet_truncated", hit)
        self.assertEqual(hit["snippet"], text)
        preview = compact_recall(result)["recommended_context"][0]
        self.assertEqual(preview["snippet_start"], 0)
        self.assertTrue(preview["snippet_truncated"])
        self.assertEqual(preview["snippet"], text[:480])

    def test_preserve_an_existing_offset_while_focusing_the_rest(self):
        rule = "Close the vent when rain starts."
        text = "Inspect the room. " * 45 + rule
        expected = {"snippet": text, "snippet_start": 25, "snippet_truncated": True}
        result = {"query": "close vent", "recommended_context": [expected.copy(), {"snippet": text}]}
        focus_recommendations(result)
        kept, shifted = result["recommended_context"]
        self.assertEqual(kept, expected)
        self.assertIn(rule, shifted["snippet"][:400])

    def test_close_clues_beat_subject_words_in_separate_sentences(self):
        rule = "For help with an access pass, call the lodge."
        distractors = ("The gallery is open every afternoon at Beacon Cove. "
                       "A path extends past the gardens to the access road.")
        filler = " Ask at reception. " * 35
        for first, last in ((distractors, rule), (rule, distractors)):
            with self.subTest(first=first):
                text = first + filler + last
                self.assertNotIn(last, text[:400])
                result = {"query": "Who can help with our access pass at Beacon Cove?",
                          "recommended_context": [{"title": "Help desk", "snippet": text}]}
                focus_recommendations(result)
                self.assertIn(rule, result["recommended_context"][0]["snippet"][:400])

    def test_closing_punctuation_keeps_sentences_separate(self):
        rule = "Use the garden entrance by the pond."
        for ending in ('."', '.”', '?»', "!’", ".)", "?]", '.”)'):
            with self.subTest(ending=ending):
                text = (f"Meet us at the entrance{ending} The garden is shut. "
                        + "Weekday schedule. " * 35 + rule)
                result = {"query": "garden entrance", "recommended_context": [{"snippet": text}]}
                focus_recommendations(result)
                self.assertIn(rule, result["recommended_context"][0]["snippet"][:400])

    def test_word_alignment_cannot_move_past_the_match(self):
        text = "Notes " + "x" * 680 + "/ferrule needs oil."
        result = {"query": "ferrule", "recommended_context": [{"snippet": text}]}
        focus_recommendations(result)
        self.assertIn("ferrule needs oil.", result["recommended_context"][0]["snippet"][:400])

    def test_distinctive_detail_beats_a_name_shared_across_recommendations(self):
        rule = "Return the projector before noon."
        text = "Reed Library circular. " + "Card holders only. " * 35 + rule
        result = {"query": "When is the projector due at Reed Library?",
                  "recommended_context": [{"snippet": text}, {"snippet": "Reed Library closed."},
                                          {"title": "Reed Library", "snippet": "Visitors welcome."}]}
        raw_preview = compact_recall(result)
        self.assertEqual(result["recommended_context"][0]["snippet"], text)
        focus_recommendations(result)
        self.assertIn(rule, result["recommended_context"][0]["snippet"][:400])
        self.assertEqual(raw_preview, compact_recall(result))

    def test_word_forms_help_only_when_the_exact_detail_is_missing(self):
        for query_word, passage_word in (
            ("receipts", "receipt"), ("recycle", "recycled"), ("Parkplatz", "Parkplätze"),
        ):
            with self.subTest(query_word=query_word):
                title = "Crossing office"
                clue = f"Ask Ana about {passage_word} before Friday."
                text = title + "\n" + "The queue is short. " * 34 + clue
                result = {"query": title + " " + query_word,
                          "recommended_context": [{"snippet": text, "title": title}]}
                focus_recommendations(result)
                self.assertIn(clue, result["recommended_context"][0]["snippet"][:400])

    def test_partial_identifiers_and_similar_spellings_cannot_displace_exact_evidence(self):
        for query, first, last in (
            ("slip", "Small receipt.", "Use a slipway."),
            ("104932", "Ledger.", "See 1049321."),
            ("parcel_42", "Dispatch.", "Use parcel_421 instead."),
            ("paintings", "Two paintings.", "The painting was missing."),
        ):
            with self.subTest(query=query):
                text = first + " Shelf notes." * 60 + " " + last
                result = {"query": query, "recommended_context": [{"snippet": text}]}
                focus_recommendations(result)
                self.assertEqual(text, result["recommended_context"][0]["snippet"])

    def test_a_title_lookup_prefers_the_rule_to_repeating_the_heading(self):
        rule = "Visitor badges expire at midnight."
        text = "Visitor badges\n" + "Sign the book by the gate. " * 26 + rule
        hit = {"title": "Visitor badges", "snippet": text}
        result = {"query": "Visitor badges", "recommended_context": [hit]}
        focus_recommendations(result)
        self.assertIn(rule, result["recommended_context"][0]["snippet"][:400])

    def test_use_a_nearby_sentence_boundary_and_keep_the_condition_before_the_match(self):
        context = "Unless the foreman is present. Keep the shutters closed until noon."
        text = "Please do not move these boxes. " * 31 + context + " More packing." * 30
        hit = {"snippet": text}
        result = {"query": "When do we keep the shutters closed?", "recommended_context": [hit]}
        focus_recommendations(result)
        focused = result["recommended_context"][0]
        self.assertIn(context, focused["snippet"][:400])
        start = focused["snippet_start"]
        self.assertEqual(text[start - 2:start], ". ")

    def test_pronouns_and_auxiliaries_do_not_outweigh_the_question(self):
        rule = "Collect badges on Tuesday."
        text = "We should tidy our desks. " + "General filing. " * 55 + rule
        result = {"query": "When should we collect our badges?",
                  "recommended_context": [{"snippet": text}]}
        focus_recommendations(result)
        self.assertIn(rule, result["recommended_context"][0]["snippet"][:400])

    def test_prefix_alone_cannot_move_a_preview(self):
        text = "Read the guide. " * 55 + "Important news for visitors."
        for query in ("What is the import procedure?", "How does the importer work?"):
            with self.subTest(query=query):
                result = {"query": query, "recommended_context": [{"snippet": text}]}
                focus_recommendations(result)
                self.assertEqual(text, result["recommended_context"][0]["snippet"])

    def test_a_shared_word_fragment_is_insufficient_even_with_a_matching_title(self):
        for query, later in (("importer", "Important"), ("register", "Registry")):
            with self.subTest(query=query):
                text = "Read the guide. " * 55 + later + " news for visitors."
                hit = {"title": "Office", "snippet": text}
                result = {"query": f"Office {query}", "recommended_context": [hit]}
                focus_recommendations(result)
                focused = result["recommended_context"][0]
                self.assertEqual(focused["snippet"], text)
                self.assertEqual(focused.get("snippet_start", 0), 0)
