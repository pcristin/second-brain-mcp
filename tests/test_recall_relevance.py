"""Offline probes for ambiguous labels, changed knowledge and missing evidence."""
from triage_test_support import GitVaultTestCase


class RecallRelevanceTests(GitVaultTestCase):
    def page(self, name, title, body, extra=""):
        self.write(f"wiki/{name}.md", f"---\ntitle: {title}\ntype: concept\n"
                   f"status: active\nprivacy: personal\n{extra}---\n# {title}\n"
                   f"Related: [[Wiki Index]]\n\n{body}\n")

    def recall(self, query, **options):
        return self.vault.recall_context(query, include_semantic=False, **options)

    def test_service_health_is_not_an_expired_personal_health_record(self):
        self.page("gym", "Weekly exercise", "Swimming lessons.",
                  'categories_json: ["health"]\nvalid_until: 2020-01-01\n')
        self.page("service", "Orchid service health", "Orchid reliability checks pass.")
        for query in ("Orchid service health history", "What was the health of Orchid service?"):
            with self.subTest(query=query):
                items = self.recall(query, include_recent=False)["recommended_context"]
                self.assertEqual(items[0]["path"], "wiki/service.md")
        historical = self.recall("health history", include_recent=False)["recommended_context"]
        self.assertEqual(historical[0]["path"], "wiki/gym.md")
        self.assertEqual(historical[0]["temporal_state"], "past")

    def test_broad_category_cannot_fill_the_entire_temporal_budget(self):
        for index in range(75):
            self.page(f"exercise-{index}", "Exercise", "Long walks.",
                      'categories_json: ["health"]\n')
        self.page("orchid", "Orchid service health", "Orchid service heartbeat.")
        for limit in (1, 25, 50):
            with self.subTest(limit=limit):
                result = self.recall("Orchid service health", limit=limit, include_recent=False)
                self.assertEqual(result["recommended_context"][0]["path"], "wiki/orchid.md")
                if limit >= 25:
                    self.assertIn("supersession_traversal_limit:64", result["temporal_warnings"])

    def test_recent_only_pages_do_not_fill_evidence_or_enter_verification(self):
        self.page("garden", "Городской сад", "Поливать вечером.")
        self.page("boats", "Sailing", "Weekend trip.")
        for query in ("quixoticflorentinxyz", "Городской сад"):
            with self.subTest(query=query):
                result = self.recall(query)
                self.assertIn("wiki/boats.md", {i["path"] for i in result["recent_context"]})
                self.assertEqual(result["related_context"], [])
                if query == "quixoticflorentinxyz":
                    self.assertEqual(result["recommended_context"], [])
                    self.assertEqual(result["retrieval_selection"]["selected_candidates"], 0)
                    self.assertIn("no_lexical_matches", result["missing_signals"])
                else:
                    self.assertEqual([i["path"] for i in result["recommended_context"]], ["wiki/garden.md"])
                    self.assertIn("title", result["recommended_context"][0]["rank_signals"])

    def test_recent_successor_inherits_a_real_match_only(self):
        self.page("old", "Amber", "Legacy guidance.", "valid_from: 2019-05-01\n")
        self.page("new", "Cobalt", "Current guidance.",
                  "valid_from: 2020-05-01\nsupersedes: wiki/old.md\n")
        self.assertEqual([item["path"] for item in self.recall("Amber")["recommended_context"]],
                         ["wiki/new.md"])
        self.assertFalse(self.recall("quixoticflorentinxyz")["recommended_context"])
        self.assertEqual(self.recall("Amber", as_of="2019-06-01")["recommended_context"][0]["path"],
                         "wiki/old.md")

    def test_navigation_only_snippet_uses_pinned_body_for_a_subject_hit(self):
        self.page("kebab", "Шашлык", "Жарить на углях.", 'categories_json: ["recipes"]\n')
        signals = dict(allowed_types=set(), lexical=[], entity=[], type=[], recent=[], missing_signals=[],
                       taxonomy=[dict(path="wiki/kebab.md", title="Шашлык", snippet="Related: [[Wiki Index]]")])
        from second_brain_mcp.recall_request import RecallRequest
        result = self.vault._rank_recall_signals(RecallRequest("cool recipes"), signals, [])
        self.assertEqual(result["recommended_context"][0]["snippet"], "Жарить на углях.")
