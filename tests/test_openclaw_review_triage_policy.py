from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "deploy" / "openclaw-review-triage-policy.md"


class OpenClawReviewTriagePolicyTests(unittest.TestCase):
    def test_jev_apply_authenticates_owner_and_reloads_stored_binding(self):
        for text in ('review:apply:<review_id>','preview_triage','apply_triage','authenticated owner','private Telegram DM','raw confidence','selected probability'):
            self.assertIn(text,self.policy)
    def setUp(self) -> None:
        self.assertTrue(POLICY.exists(), f"missing policy: {POLICY}")
        self.policy = POLICY.read_text(encoding="utf-8")

    def test_primary_card_supports_substantive_judgment(self) -> None:
        self.assertIn("Lead with the actual", self.policy)
        self.assertIn("short quoted source excerpts", self.policy)
        self.assertIn("plain-language", self.policy)
        self.assertIn("exactly what each consequential action does", self.policy)
        self.assertIn("Routine category uncertainty", self.policy)
        self.assertIn(
            "top-level `message` must contain the complete compact card text",
            self.policy,
        )
        self.assertIn("Do not use a placeholder such as `Sent`", self.policy)

    def test_callback_identity_and_non_mutating_actions_are_preserved(self) -> None:
        for action in ("promote", "resolve", "later", "details"):
            self.assertIn(f'"value": "review:{action}:<review_id>"', self.policy)
        self.assertIn("Details and Later do not mutate", self.policy)
        self.assertIn("exact review ID", self.policy)

    def test_details_view_has_four_readable_sections(self) -> None:
        for section in (
            "Identity and status",
            "Why flagged",
            "Evidence and provenance",
            "Recommended action",
        ):
            self.assertIn(section, self.policy)
        self.assertIn("Do not dump raw provenance JSON", self.policy)

    def test_cards_use_installed_sender_markdown_for_readable_hierarchy(self) -> None:
        for marker in (
            "**Link this memory to Atlas?**",
            "**This note**",
            "**Your choice**",
            "📌 IDENTITY",
            "⚠️ WHY FLAGGED",
            "🔗 EVIDENCE",
            "💡 RECOMMENDATION",
        ):
            self.assertIn(marker, self.policy)
        self.assertIn("**Link this memory to Atlas?**\nStorage choice", self.policy)
        self.assertIn("Keep numeric", self.policy)
        self.assertIn("**Your choice**\nApply link", self.policy)
        self.assertIn("punctuation and HTML delimiters", self.policy)
        self.assertIn("same bold Markdown headings and actual newlines", self.policy)
        for tag in ("<h3>", "<p>", "<br>", "<hr>"):
            self.assertNotIn(tag, self.policy)

    def test_project_gardening_and_connection_requests_stay_bounded(self) -> None:
        for prompt in (
            "Bring me up to speed on Atlas",
            "This changed: Atlas now uses B",
            "Show five useful memory cleanups",
            "How does this article relate to my active projects?",
        ):
            self.assertIn(prompt, self.policy)
        self.assertIn("content_sha256", self.policy)
        self.assertIn("Do not apply any proposal until the owner selects", self.policy)
        self.assertIn("vague “clean everything” request is not selection", self.policy)
        self.assertIn("It returns", self.policy)
        self.assertIn("existing explicit review and", self.policy)
        self.assertIn("Ordinary requested memory capture remains autonomous", self.policy)


if __name__ == "__main__":
    unittest.main()
