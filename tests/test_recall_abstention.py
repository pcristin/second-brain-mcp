"""Fast recall can withhold a topical match without hiding it from browsing."""
from unittest.mock import patch

from second_brain_mcp.recall_projection import compact_recall
from second_brain_mcp.recall_request import RecallRequest
from second_brain_mcp.read_verification_views import candidates
from second_brain_mcp.tool_executor import ToolExecutor
from triage_test_support import GitVaultTestCase


class RecallAbstentionTests(GitVaultTestCase):
    def page(self, name, title, body, extra=""):
        self.write(f"wiki/{name}.md", f"---\ntitle: {title}\ntype: concept\n"
                   f"status: active\nprivacy: personal\n{extra}---\n# {title}\n\n{body}\n")

    def recall(self, query, **kwargs):
        return self.vault.recall_context(query, include_semantic=False, **kwargs)

    def test_project_alone_is_not_a_price(self):
        self.page("hall", "Lantern Hill", "Entrance is through the north door.")
        self.page("bus", "Lantern Hill bus", "The bus departs at 11:00.")
        self.page("garden", "Lantern Hill garden", "Watch for sunflowers.")
        result = self.recall("What is the admission price for Lantern Hill?", limit=1)
        for view in (result, compact_recall(result)):
            self.assertFalse(view["degraded"])
            self.assertEqual(view["recommended_context"], [])
            self.assertEqual(view["related_context"], [])
            self.assertEqual(candidates(view), [])
            selection = view["retrieval_selection"]
            self.assertEqual(selection["selected_candidates"], 0)
            self.assertEqual(selection["abstention"], {"reason": "missing_detail", "detail": "price"})
            self.assertIn("keywords", selection["notice"])
        self.assertTrue(result["recent_context"])
        self.assertTrue(self.recall("Lantern Hill admission price")["recommended_context"])

    def test_no_match_and_abstention_are_different(self):
        self.page("park", "Driftwood station", "Follow the purple trail.")
        result = self.recall("quixoticflorentinxyz", include_recent=False)
        self.assertFalse(result["recommended_context"])
        self.assertNotIn("abstention", result["retrieval_selection"])
        self.assertIn("no_lexical_matches", result["missing_signals"])

    def test_field_and_subject_must_occur_together(self):
        self.page("boat", "Fern Wharf", "Pets must stay out on the deck.")
        self.page("flight", "Airport shuttle", "The fare is five euros.")
        result = self.recall("Is there a fare for pets at Fern Wharf?", include_recent=False)
        self.assertEqual(result["recommended_context"], [])
        self.assertEqual(result["mode"], "lexical_only")
        self.assertEqual(result["retrieval_selection"]["abstention"]["detail"], "price")
        self.page("ticket", "Fern Wharf tickets", "Pets ride free.")
        self.assertIn("wiki/ticket.md", [r["path"] for r in self.recall(
            "Is there a fare for pets at Fern Wharf?")["recommended_context"]])

    def test_keep_the_value_when_another_note_matches_the_wording_better(self):
        self.page("price", "Sequoia", "Entry is $5.")
        self.page("access", "Sequoia admission", "The office closes at sunset.")
        result = self.recall("What is the admission price for Sequoia?")
        self.assertIn("wiki/price.md", [r["path"] for r in result["recommended_context"]])

    def test_do_not_borrow_a_count_from_another_subject_or_a_calendar(self):
        query = "How many kayaks can I rent at Otter Landing?"
        self.page("kayak", "Otter Landing kayaks", "Kayaks are available near the boathouse.")
        self.page("boat", "Otter Landing", "The boathouse has four canoes.")
        self.page("date", "Otter Landing kayaks", "The kayaks arrived in 2023.")
        result = self.recall(query)
        self.assertFalse(result["recommended_context"])
        self.page("kayak", "Otter Landing kayaks", "We have six available to rent.")
        self.assertIn("wiki/kayak.md", [r["path"] for r in self.recall(query)["recommended_context"]])

    def test_count_can_be_paraphrased_in_another_note(self):
        self.page("trip", "Otter Landing kayaks", "Take the river path.")
        self.page("rental", "Otter Landing rentals", "You can rent up to three boats.")
        result = self.recall("How many kayaks can I rent at Otter Landing?")
        self.assertIn("wiki/rental.md", [r["path"] for r in result["recommended_context"]])

    def test_time_conjunction_and_distributive_are_not_values(self):
        self.page("climbing", "Granite Club", "Each rope is inspected once we get back.")
        for query in ("How many ropes did Granite Club order?",
                      "How many times can I climb with Granite Club?"):
            with self.subTest(query=query):
                self.assertFalse(self.recall(query)["recommended_context"])

    def test_payment_questions_require_more_than_an_unrelated_number(self):
        self.page("cafe", "Holly Cafe", "We order lunch for six colleagues at Holly Cafe.")
        self.page("food", "Holly Cafe menu", "The lunch menu changes at noon.")
        for query in ("How much did we pay for lunch at Holly Cafe?",
                      "What does Holly Cafe charge for lunch?"):
            with self.subTest(query=query):
                result = self.recall(query)
                self.assertFalse(result["recommended_context"])
                self.assertEqual(result["retrieval_selection"]["abstention"]["detail"], "price")
        self.page("sale", "Holly Cafe", "Lunch was £42 for the group.")
        self.assertTrue(self.recall("How much did we pay for lunch at Holly Cafe?")["recommended_context"])

    def test_quantity_questions_can_have_non_numeric_answers(self):
        for question, body in (
            ("How much is the Driftwood day pass?", "Driftwood day passes are free."),
            ("How often can I visit Driftwood?", "Visits to Driftwood are not permitted."),
            ("How many times can I renew the Driftwood pass?", "Driftwood pass renewals: 3."),
            ("How long does Driftwood keep reports?", "Driftwood retains reports for a fortnight."),
        ):
            with self.subTest(question=question):
                self.page("office", "Driftwood", body)
                self.assertTrue(self.recall(question)["recommended_context"])

    def test_incidental_field_names_do_not_change_the_question_type(self):
        self.page("route", "Fountain service", "The bus route begins by the dam.")
        for query in ("Which route leads to the budget hostel near Fountain?",
                      "What runs past the weight room at Fountain?",
                      "How do I pay the fare at Fountain?"):
            with self.subTest(query=query):
                self.assertTrue(self.recall(query)["recommended_context"])

    def test_incidental_numbers_do_not_supply_dates_times_or_phone_numbers(self):
        for query, detail, answer in (
            ("What is the opening date for Willow Park?", "date", "Opening on 2027-03-16."),
            ("What time does Willow Park open?", "time", "The gates open at 8am."),
            ("What is the phone number for Willow Park?", "phone", "Office 555-0100."),
        ):
            with self.subTest(query=query):
                self.page("park", "Willow Park", "We printed 12 maps in 2024.")
                result = self.recall(query)
                self.assertFalse(result["recommended_context"])
                self.assertEqual(result["retrieval_selection"]["abstention"]["detail"], detail)
                self.page("park", "Willow Park", answer)
                self.assertTrue(self.recall(query)["recommended_context"])

    def test_price_without_any_subject_match_is_not_support(self):
        self.page("menu", "Meadow Inn", "Price of a meal is $20.")
        result = self.recall("What is the price of Driftwood?", include_recent=False)
        self.assertFalse(result["recommended_context"])
        self.assertEqual(result["retrieval_selection"]["abstention"]["detail"], "price")

    def test_calendar_and_price_formats_are_not_contact_numbers_or_opening_times(self):
        self.page("park", "Willow Park", "Maps were $12.50 on 2026-06-13.")
        for query in ("What time does Willow Park open?", "What is the phone number for Willow Park?"):
            with self.subTest(query=query):
                self.assertFalse(self.recall(query)["recommended_context"])

    def test_clock_words_need_time_context(self):
        query = "What time does Willow Park open?"
        self.page("park", "Willow Park", "We have three gates and a single kiosk.")
        self.assertFalse(self.recall(query)["recommended_context"])
        for answer in ("The gates open at nine.", "The gates open at 9.", "Nine to five."):
            with self.subTest(answer=answer):
                self.page("park", "Willow Park", answer)
                self.assertTrue(self.recall(query)["recommended_context"])

    def test_price_of_same_service_at_another_provider_is_not_support(self):
        self.page("cafe", "Holly Cafe", "Lunch served here.")
        self.page("menu", "Meadow Inn", "Lunch is $20.")
        query = "What does Holly Cafe charge for lunch?"
        result = self.recall(query, include_recent=False)
        self.assertFalse(result["recommended_context"])
        self.assertEqual(result["retrieval_selection"]["abstention"]["detail"], "price")
        self.page("menu", "Holly Cafe menu", "Lunch is $20.")
        self.assertTrue(self.recall(query)["recommended_context"])

    def test_a_linked_replacement_may_not_repeat_the_subject(self):
        for old, new in (("", "supersedes: wiki/old.md\n"), ("superseded_by: wiki/new.md\n", "")):
            self.page("old", "Lantern", "Retired.", "valid_from: 2025-01-01\n" + old)
            self.page("new", "Juniper", "The price is $25.", "valid_from: 2025-02-01\n" + new)
            for recent in (False, True):
                for query in ("What does Lantern cost?", "What is the price of Lantern?"):
                    with self.subTest(old=old, recent=recent, query=query):
                        view = self.recall(query, include_recent=recent)
                        self.assertEqual([p["path"] for p in view["recommended_context"]], ["wiki/new.md"])

    def test_replacements_still_need_their_own_value(self):
        for old, new in (("", "supersedes: wiki/old.md\n"), ("superseded_by: wiki/new.md\n", "")):
            for body in ("There is a gate.", "Admission was $20."):
                self.page("old", "Lantern", body, "valid_from: 2025-01-01\n" + old)
                self.page("new", "Juniper", "Enter through the arch.", "valid_from: 2025-02-01\n" + new)
                for query in ("What does Lantern cost?", "What is the entry fee for Juniper?"):
                    with self.subTest(old=old, body=body, query=query):
                        view = self.recall(query)
                        self.assertFalse(view["recommended_context"])
                        self.assertEqual(view["retrieval_selection"]["abstention"]["detail"], "price")

    def test_an_unrelated_revision_cannot_supply_another_subjects_price(self):
        self.page("hall", "Lantern Hall", "The gate faces east.")
        self.page("old", "Fern Wharf", "We sell tickets.", "valid_from: 2025-01-01\n")
        self.page("new", "Marina", "Ticket price is $25.", "valid_from: 2025-02-01\nsupersedes: wiki/old.md\n")
        query = "What is the ticket price at Lantern Hall?"
        self.assertFalse(self.recall(query)["recommended_context"])

    def test_only_the_visible_revision_can_supply_a_price_across_two_renames(self):
        self.page("old", "Lantern", "Entry is $10.", "valid_from: 2025-01-01\n")
        self.page("mid", "Juniper", "Entry is $20.", "valid_from: 2025-02-01\nsupersedes: wiki/old.md\n")
        revision = "valid_from: 2025-03-01\nsupersedes: wiki/mid.md\n"
        self.page("new", "Marina", "Find the gate on the left.", revision)
        query = "What does Lantern cost?"
        self.assertFalse(self.recall(query, include_recent=False)["recommended_context"])
        self.page("new", "Marina", "Entry is $25.", revision)
        for date, expected in (("2025-02-15", "mid"), ("2025-04-15", "new")):
            with self.subTest(date=date):
                view = self.recall(query, include_recent=False, as_of=date)
                self.assertEqual([p["path"] for p in view["recommended_context"]], [f"wiki/{expected}.md"])

    def test_single_value_requests_with_and_without_the_detail(self):
        for query, detail, answer in (
            ("What does Sequoia cost?", "price", "Tickets are €40."),
            ("What is Sequoia’s budget?", "price", "We got a grant of £500."),
            ("What is the delivery date for Sequoia?", "date", "Due next Monday."),
            ("What time does Sequoia open?", "time", "The doors open at dawn."),
            ("What time does Sequoia open?", "time", "Visitors enter at 08:00."),
            ("What is the conversion rate for Sequoia?", "rate", "It reached 8%."),
            ("How long has Sequoia been open?", "duration", "Visitors welcome since 2016."),
            ("How many teams entered Sequoia?", "quantity", "Just three."),
            ("How many times can I book Sequoia?", "frequency", "You get 3 bookings."),
            ("What is the email address for Sequoia?", "email", "Write to office@example.invalid."),
            ("What is the phone number for Sequoia?", "phone", "Call +1 202 555 0100."),
            ("Which camera model does Sequoia use?", "model", "We film with an S-350."),
            ("What is the router model for Sequoia?", "model", "We picked the Nimbus."),
        ):
            with self.subTest(query=query):
                self.page("hall", "Sequoia", "Hosts an exhibition upstairs.")
                result = self.recall(query, include_recent=False)
                self.assertEqual(result["recommended_context"], [])
                self.assertEqual(result["retrieval_selection"]["abstention"]["detail"], detail)
                self.page("hall", "Sequoia", answer)
                result = self.recall(query, include_recent=False)
                self.assertTrue(result["recommended_context"])

    def test_preserve_cross_language_evidence(self):
        self.page("trail", "Driftwood Trail", "Вход бесплатный.")
        result = self.recall("What is the entrance fee for Driftwood Trail?")
        self.assertTrue(result["recommended_context"])
        self.assertNotIn("abstention", result["retrieval_selection"])

    def test_protect_other_question_types_and_non_literal_times(self):
        self.page("stage", "Granite Club", "The concert begins after the dinner service.")
        self.assertTrue(self.recall("What time is the Granite Club concert?")["recommended_context"])
        self.page("stage", "Granite Club", "We model our itinerary on a local camp.")
        self.assertTrue(self.recall("What should we model our Granite Club itinerary on?")["recommended_context"])

    def test_keep_semantic_candidates_and_suppress_only_within_the_budget(self):
        self.page("bay", "Lantern Bay", "All passengers ride as our guests.")
        item = dict(path="wiki/bay.md", title="Lantern Bay", score=0.85)
        query = "What is the fare at Lantern Bay?"
        local = dict(allowed_types=set(), lexical=[item], entity=[], type=[], recent=[], missing_signals=[])
        result = self.vault._rank_recall_signals(RecallRequest(query), local, [item])
        self.assertTrue(result["recommended_context"])
        self.assertNotIn("abstention", result["retrieval_selection"])
        self.page("bay", "Lantern Bay", "A place to swim. " * 8100)
        result = self.vault._rank_recall_signals(RecallRequest(query), local, [])
        self.assertTrue(result["recommended_context"])

    def test_value_cues_keep_the_source_even_when_the_field_is_paraphrased(self):
        for question, body in (
            ("What is the entrance fee for Driftwood?", "Everyone gets in free."),
            ("What is the budget for Driftwood?", "We set aside €850."),
            ("How many bikes fit in the Driftwood rack?", "Room for sixteen bicycles."),
            ("How many times can I visit Driftwood?", "You may return twice."),
            ("How long is the Driftwood tour?", "Allow half an hour."),
            ("What year did Driftwood open?", "The first visitors arrived in 1987."),
            ("What is the weight of the Driftwood parcel?", "It comes to 2.5kg."),
        ):
            with self.subTest(question=question):
                self.page("station", "Driftwood station", body)
                response = self.recall(question, include_recent=False)
                self.assertIn("wiki/station.md", [r["path"] for r in response["recommended_context"]])
                self.assertNotIn("abstention", response["retrieval_selection"])

    def test_current_eligible_text_only_and_not_just_the_excerpt(self):
        query = "What year did Driftwood open?"
        self.page("park", "Driftwood station", "The gate is open.", "scope: east\n")
        self.page("other", "Driftwood station", "Opened in 1988.", "scope: west\n")
        self.page("old", "Driftwood station", "Opened in 1999.",
                  "scope: east\nretracted_at: 2025-02-02\n")
        result = self.recall(query, scope="east", include_recent=False)
        self.assertEqual(result["recommended_context"], [])
        self.assertEqual(result["retrieval_selection"]["scope_match"], "none")
        self.assertEqual(result["retrieval_selection"]["abstention"]["detail"], "year")
        self.page("park", "Driftwood station", "The gate is open. " * 220 + "Built in 1993.", "scope: east\n")
        result = self.recall(query, scope="east", include_recent=False)
        self.assertEqual([r["path"] for r in result["recommended_context"]], ["wiki/park.md"])

    def test_compound_questions_and_other_modes_keep_their_evidence(self):
        self.page("tour", "Driftwood tour", "Start at the gate.")
        for question, mode in (
            ("Where does the Driftwood tour start?", "fast"),
            ("What is the fee for Driftwood and where do I start?", "fast"),
            ("How long is the Driftwood tour? Where do I start?", "fast"),
            ("What is the fee for Driftwood?", "balanced"),
        ):
            with self.subTest(question=question, mode=mode):
                result = self.recall(question, mode=mode)
                self.assertTrue(result["recommended_context"])
                self.assertNotIn("abstention", result["retrieval_selection"])

    def test_abstention_does_not_feed_the_verifier(self):
        self.page("tour", "Driftwood tour", "Meet at the gate at 11:30.")
        with (patch("second_brain_mcp.read_verification.enabled", return_value=True),
              patch("second_brain_mcp.read_verification_views.verify", return_value={"sources": []}) as verify):
            result = self.vault.recall_context("What is the price of the Driftwood tour?",
                                               include_recent=False, agent_view="compact")
            verify.assert_not_called()
            self.recall("Driftwood tour", include_recent=False)
            verify.assert_called_once()
        self.assertFalse(result["recommended_context"])
        self.assertEqual(result["retrieval_selection"]["abstention"]["detail"], "price")

    def test_related_evidence_can_prevent_abstention(self):
        self.page("main", "Sequoia tour", "The Sequoia tour meets downstairs.")
        self.page("other", "Sequoia", "Tours cost €10.")
        result = self.recall("What is the price of the Sequoia tour?", limit=1, include_recent=False)
        self.assertEqual([item["path"] for item in result["recommended_context"]], ["wiki/main.md"])
        self.assertEqual([item["path"] for item in result["related_context"]], ["wiki/other.md"])
        self.assertNotIn("abstention", result["retrieval_selection"])

    def test_search_errors_do_not_masquerade_as_unsupported_questions(self):
        self.page("tour", "Driftwood tour", "Meet at the gate.")
        with patch("second_brain_mcp.vault_recall.QueryEmbeddingCache.get", side_effect=OSError):
            result = self.vault.recall_context("What is the price of the Driftwood tour?")
        self.assertTrue(result["recommended_context"])
        self.assertTrue(result["degraded"])
        self.assertIn("query_cache_failure", result["degraded_reasons"])
        self.assertNotIn("abstention", result["retrieval_selection"])

    def test_cached_source_pool_conflicts_and_identifiers_are_preserved(self):
        self.page("one", "Driftwood tour PR 1234", "Meet at the gate.")
        self.vault.rebuild_retrieval_index()
        question = "What is the price for Driftwood?"
        self.assertTrue(self.recall(question, refresh_index=False)["recommended_context"])
        self.assertTrue(self.recall("What is the price in Driftwood PR 1234?")["recommended_context"])
        for value in ("blue", "yellow"):
            self.page(value, "Driftwood tour", "## Structured Claims\n```json\n"
                      '[{"subject":"Driftwood tour","relation":"uses","value":"' + value
                      + '","scope":"forest"}]\n```', "scope: forest\n")
        response = self.recall(question, scope="forest")
        self.assertTrue(response["conflicts"])
        self.assertEqual({entry["path"] for entry in response["recommended_context"]},
                         {"wiki/blue.md", "wiki/yellow.md"})
        self.assertNotIn("abstention", response["retrieval_selection"])

    def test_mcp_clients_can_browse_and_retry_with_the_same_filters(self):
        self.page("tour", "Driftwood tour", "Meet at the gate.", "scope: east\n")
        self.page("park", "Driftwood park", "Tickets cost $20.", "scope: west\n")
        executor = ToolExecutor(self.vault)
        for compact in (False, True):
            options = dict(compact=compact, scope="east", include_recent=False)
            result = executor.execute("recall_context", dict(options, query="What is the fee for Driftwood?"))
            self.assertFalse(result.is_error)
            view = result.structured_content
            self.assertFalse(view["recommended_context"])
            self.assertEqual(view["retrieval_selection"]["abstention"]["detail"], "price")
            self.assertNotIn("wiki/park.md", str(view))
            result = executor.execute("recall_context", dict(options, query="Driftwood"))
            self.assertFalse(result.is_error)
            self.assertEqual([r["path"] for r in result.structured_content["recommended_context"]],
                             ["wiki/tour.md"])
