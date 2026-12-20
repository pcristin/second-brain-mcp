"""Focused regression tests for transport-independent vault linting."""

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class VaultLintTests(VaultTestCase):
    def test_lint_vault_reports_frontmatter_broken_links_and_orphans(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "bad.md").write_text(
            "# Bad\n\nBroken [[Missing Page]]\n\n## Empty\n", encoding="utf-8"
        )

        issues = Vault(root).lint_vault()

        issue_codes = {issue["code"] for issue in issues}
        self.assertIn("missing_frontmatter", issue_codes)
        self.assertIn("missing_title", issue_codes)
        self.assertIn("broken_wikilink", issue_codes)
        self.assertIn("empty_section", issue_codes)
        self.assertIn("orphan_page", issue_codes)

    def test_lint_vault_accepts_source_pages_with_url_provenance(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "sources").mkdir(parents=True)
        (root / "wiki" / "sources" / "article.md").write_text(
            "---\n"
            'title: "Article Source"\n'
            "type: source\n"
            "status: active\n"
            "privacy: personal\n"
            "created: 2026-07-08\n"
            "updated: 2026-07-08\n"
            "sources:\n"
            '  - "https://example.invalid/article"\n'
            "confidence: medium\n"
            "review_required: false\n"
            "---\n\n"
            "# Article Source\n\n"
            "Related: [[Wiki Index]]\n",
            encoding="utf-8",
        )
        (root / "wiki" / "sources" / "missing.md").write_text(
            "---\n"
            'title: "Missing Source"\n'
            "type: source\n"
            "status: active\n"
            "privacy: personal\n"
            "created: 2026-07-08\n"
            "updated: 2026-07-08\n"
            "confidence: medium\n"
            "review_required: false\n"
            "---\n\n"
            "# Missing Source\n\n"
            "Related: [[Wiki Index]]\n",
            encoding="utf-8",
        )

        issues = Vault(root).lint_vault()
        missing_reference_paths = {
            issue["path"]
            for issue in issues
            if issue["code"] == "source_missing_reference"
        }

        self.assertNotIn("wiki/sources/article.md", missing_reference_paths)
        self.assertIn("wiki/sources/missing.md", missing_reference_paths)


if __name__ == "__main__":
    unittest.main()
