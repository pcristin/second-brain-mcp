"""Focused regression tests: writes."""

from unittest.mock import patch

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class VaultWriteTests(VaultTestCase):
    def test_tool_executor_dispatches_read_tool(self):
        from second_brain_mcp.tool_executor import ToolExecutor
        from second_brain_mcp.vault import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "memory.md").write_text(
            "# Durable Memory\nDurable agent memory.\n", encoding="utf-8"
        )
        executor = ToolExecutor(Vault(root))

        result = executor.execute(
            "search_wiki", {"query": "durable memory"}
        )

        self.assertFalse(result.is_error)
        self.assertEqual(
            result.structured_content["items"][0]["path"],
            "wiki/concepts/memory.md",
        )

    def test_read_page_blocks_path_traversal(self):
        from second_brain_mcp.server import Vault

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name) / "vault"
        (root / "wiki").mkdir(parents=True)
        (root / "wiki" / "index.md").write_text("# Index\n", encoding="utf-8")

        vault = Vault(root)

        with self.assertRaisesRegex(ValueError, "path is outside vault"):
            vault.read_page("../outside.md")

    def test_read_page_blocks_raw_private(self):
        from second_brain_mcp.server import Vault

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name) / "vault"
        private = root / "raw" / "private"
        private.mkdir(parents=True)
        (private / "secret.md").write_text("do not expose\n", encoding="utf-8")

        vault = Vault(root)

        with self.assertRaisesRegex(ValueError, "raw/private is not exposed"):
            vault.read_page("raw/private/secret.md")

    def test_search_wiki_returns_matching_markdown_only_from_wiki(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "raw" / "sources").mkdir(parents=True)
        (root / "wiki" / "concepts" / "memory.md").write_text(
            "# Durable Memory\nDurable agent memory.\n", encoding="utf-8"
        )
        (root / "raw" / "sources" / "memory.md").write_text(
            "# Raw Memory\nShould not be searched.\n", encoding="utf-8"
        )

        vault = Vault(root)

        results = vault.search_wiki("durable memory")

        self.assertEqual(results[0]["path"], "wiki/concepts/memory.md")
        self.assertEqual(results[0]["title"], "Durable Memory")
        self.assertGreater(results[0]["score"], 0)
        self.assertEqual(results[0]["snippets"][0]["line"], 1)
        self.assertIn("Durable", results[0]["snippets"][0]["text"])

    def test_list_recent_sorts_markdown_pages_by_mtime(self):
        from second_brain_mcp.server import Vault

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name) / "vault"
        (root / "wiki").mkdir(parents=True)
        older = root / "wiki" / "older.md"
        newer = root / "wiki" / "newer.md"
        older.write_text("# Older\n", encoding="utf-8")
        newer.write_text("# Newer\n", encoding="utf-8")
        os.utime(older, (1_700_000_000, 1_700_000_000))
        os.utime(newer, (1_700_000_100, 1_700_000_100))

        vault = Vault(root)

        self.assertEqual(
            [item["path"] for item in vault.list_recent(limit=1)], ["wiki/newer.md"]
        )

    def test_list_recent_preserves_rglob_order_for_tied_nested_files(self):
        from second_brain_mcp.vault import Vault
        _, root = self.make_root()
        paths = ('wiki/a/a.md', 'wiki/b/b.md', 'wiki/a/nest/n.md', 'wiki/c.md')
        for rel in paths:
            page = root / rel
            page.parent.mkdir(parents=True, exist_ok=True)
            page.write_text('# Related note')
            os.utime(page, (100, 100))
        expected = [page.relative_to(root).as_posix() for page in (root/'wiki').rglob('*.md')
                    if page.relative_to(root).as_posix() in paths]
        self.assertEqual([item['path'] for item in Vault(root).list_recent(10) if item['path'] in paths],
                         expected)

    def test_list_recent_reads_only_pages_needed_for_trusted_results(self):
        from second_brain_mcp.server import Vault

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name) / "vault"
        wiki = root / "wiki"
        wiki.mkdir(parents=True)
        external = wiki / "external.md"
        recent = wiki / "recent.md"
        older = wiki / "older.md"
        external.write_text(
            "---\ntrust_zone: external\n---\n# External\n", encoding="utf-8"
        )
        recent.write_text("# Recent\n", encoding="utf-8")
        older.write_text("# Older\n", encoding="utf-8")
        os.utime(external, (1_700_000_200, 1_700_000_200))
        os.utime(recent, (1_700_000_100, 1_700_000_100))
        os.utime(older, (1_700_000_000, 1_700_000_000))
        vault = Vault(root)

        original_read_text = Path.read_text
        read_paths = []

        def record_read(path, *args, **kwargs):
            if path.suffix == ".md" and path.is_relative_to(wiki):
                read_paths.append(path)
            return original_read_text(path, *args, **kwargs)

        with patch.object(Path, "read_text", new=record_read):
            results = vault.list_recent(limit=1)

        self.assertEqual([item["path"] for item in results], ["wiki/recent.md"])
        self.assertEqual(read_paths, [external, recent])

    def test_list_reviews_reads_review_files(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        reviews = root / "reviews"
        reviews.mkdir(parents=True)
        (reviews / "inbox.md").write_text(
            "# Inbox\n\n"
            "## [2026-07-21T12:00:00Z] Review this\n\n"
            "- Status: unresolved\n"
            "- Privacy: personal\n"
            "- Context: Needs a decision.\n",
            encoding="utf-8",
        )
        (reviews / "resolved.md").write_text("# Resolved\n", encoding="utf-8")

        vault = Vault(root)
        result = vault.list_reviews(include_raw=True)

        self.assertIn("Review this", result["inbox"])
        self.assertEqual(result["resolved"], "# Resolved\n")
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["title"], "Review this")
        self.assertEqual(result["items"][0]["status"], "unresolved")
        self.assertEqual(result["items"][0]["created_at"], "2026-07-21T12:00:00Z")
        self.assertRegex(result["items"][0]["review_id"], r"^[0-9a-f]{16}$")

    def test_list_reviews_returns_empty_for_missing_optional_files(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()

        result = Vault(root).list_reviews()

        self.assertEqual(result["inbox"], "")
        self.assertEqual(result["resolved"], "")
        self.assertEqual(result["items"], [])
        self.assertEqual(result["total"], 0)
        self.assertEqual(result["next_cursor"], "")
        self.assertRegex(result["queue_fingerprint"], r"^[0-9a-f]{64}$")
        self.assertEqual(result["status"], "ok")

    def test_write_tools_require_enable_flag(self):
        from second_brain_mcp.server import Vault

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name) / "vault"
        vault = Vault(root)

        with self.assertRaisesRegex(ValueError, "write tools are disabled"):
            vault.save_memory(title="Test", content="Durable note")

    def test_save_memory_creates_page_and_log(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)

        result = vault.save_memory(title="Test Memory", content="This should persist.")

        self.assertEqual(result["path"][:13], "wiki/queries/")
        page = root / result["path"]
        page_text = page.read_text(encoding="utf-8")
        self.assertIn("title: Test Memory", page_text)
        self.assertIn("[[Wiki Index]]", page_text)
        self.assertIn("# Test Memory", page_text)
        self.assertIn("[[", (root / "wiki" / "index.md").read_text(encoding="utf-8"))
        self.assertIn("[[", (root / "wiki" / "queries" / "index.md").read_text(encoding="utf-8"))
        self.assertIn(
            "saved through second-brain MCP",
            (root / "wiki" / "log.md").read_text(encoding="utf-8"),
        )
        self.assertFalse(result["commit"]["committed"])

    def test_save_memory_quotes_yaml_frontmatter_scalars(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)

        result = vault.save_memory(
            title='Colon: "quoted" memory',
            content="This should persist.",
            sources=["wiki/index.md", "source:with:colon"],
        )

        page_text = (root / result["path"]).read_text(encoding="utf-8")
        self.assertIn('title: "Colon: \\"quoted\\" memory"', page_text)
        self.assertIn('  - "source:with:colon"', page_text)

    def test_save_memory_rejects_sensitive_content(self):
        from second_brain_mcp.server import Vault

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name) / "vault"
        vault = Vault(root, write_enabled=True)

        with self.assertRaisesRegex(ValueError, "sensitive"):
            vault.save_memory(title="Bad", content="token=abc123")

    def test_save_memory_preserves_distinct_content_with_same_title(self):
        from second_brain_mcp.server import PAGE_TYPES, Vault

        expected = {
            "goal",
            "project",
            "idea",
            "person",
            "source",
            "decision",
            "query",
            "retro",
            "concept",
            "overview",
            "log",
        }
        self.assertTrue(expected.issubset(set(PAGE_TYPES)))
        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)

        first = vault.save_memory(title="Duplicate Title", content="First note.", page_type="idea")
        second = vault.save_memory(title="Duplicate Title", content="Second note.", page_type="idea")

        self.assertNotIn("duplicate_of", second)
        self.assertNotEqual(second["path"], first["path"])

    def test_ingest_source_creates_raw_source_summary_indexes_and_log(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)

        result = vault.ingest_source(
            title="Useful Source",
            content="Durable fact one.\nDurable fact two.",
            source_type="note",
            privacy="personal",
            notes="Reviewed manually.",
        )

        self.assertTrue(result["raw_path"].startswith("raw/sources/"))
        self.assertTrue(result["summary_path"].startswith("wiki/sources/"))
        self.assertIn("title: Useful Source", (root / result["summary_path"]).read_text(encoding="utf-8"))
        self.assertIn("[[Wiki Index]]", (root / result["summary_path"]).read_text(encoding="utf-8"))
        self.assertIn("[[", (root / "wiki" / "sources" / "index.md").read_text(encoding="utf-8"))
        self.assertIn("ingest_source", (root / "wiki" / "log.md").read_text(encoding="utf-8"))

    def test_ingest_source_records_provenance_review_metadata_without_canonical_promotion(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)
        content = "Imported paragraph one.\n\nImported paragraph two."
        expected_hash = "sha256:" + hashlib.sha256(content.strip().encode("utf-8")).hexdigest()

        result = vault.ingest_source(
            title="Imported HTML Source",
            content=content,
            source_uri="file:///tmp/imported.html",
            source_type="html",
            privacy="personal",
        )

        self.assertEqual(result["content_hash"], expected_hash)
        self.assertEqual(result["source_uri"], "file:///tmp/imported.html")
        self.assertTrue(result["review_required"])
        self.assertEqual(result["review"]["status"], "unresolved")
        self.assertEqual(result["review"]["reason"], "source_ingest_requires_review")

        raw_text = (root / result["raw_path"]).read_text(encoding="utf-8")
        summary_text = (root / result["summary_path"]).read_text(encoding="utf-8")
        self.assertIn(f'content_hash: "{expected_hash}"', raw_text)
        self.assertIn("updated:", raw_text)
        self.assertIn('source_uri: "file:///tmp/imported.html"', raw_text)
        self.assertIn(f'content_hash: "{expected_hash}"', summary_text)
        self.assertIn('source_uri: "file:///tmp/imported.html"', summary_text)
        self.assertIn("review_required: true", summary_text)
        self.assertIn("## Promotion Review", summary_text)

        for canonical_dir in ("decisions", "projects", "concepts", "goals", "ideas", "people", "queries", "retros"):
            path = root / "wiki" / canonical_dir
            self.assertFalse(path.exists(), canonical_dir)

    def test_mcp_ingest_source_writes_without_confirmation_or_openai(self):
        from second_brain_mcp.server import Vault
        from second_brain_mcp.tool_executor import ToolExecutor

        _temp_dir, root = self.make_root()
        executor = ToolExecutor(
            Vault(root, write_enabled=True, openai_enabled=False)
        )

        result = executor.execute(
            "ingest_source",
            {
                "title": "MCP Imported Source",
                "content": "Source text that should remain reviewable.",
                "source_uri": "https://example.invalid/source",
                "source_type": "web",
            },
        )

        self.assertFalse(result.is_error)
        self.assertNotIn("confirm", result.content[0]["text"].lower())
        structured = result.structured_content
        self.assertTrue((root / structured["raw_path"]).exists())
        self.assertTrue((root / structured["summary_path"]).exists())
        self.assertTrue(structured["review_required"])
        self.assertEqual(structured["source_uri"], "https://example.invalid/source")

    def test_ingest_source_rejects_sensitive_content(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)

        with self.assertRaisesRegex(ValueError, "sensitive"):
            vault.ingest_source(title="Bad Source", content="api_key=abc123")

    def test_ingest_source_validates_source_path_when_source_uri_is_present(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)

        with self.assertRaisesRegex(ValueError, "sensitive"):
            vault.ingest_source(
                title="Bad Provenance",
                content="Safe imported content.",
                source_uri="https://example.invalid/source",
                source_path="api_key=abc123",
            )

    def test_append_review_appends_inbox(self):
        from second_brain_mcp.server import Vault

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name) / "vault"
        vault = Vault(root, write_enabled=True)

        result = vault.append_review(title="Check this", content="Needs a human decision.")

        self.assertEqual(result["path"], "reviews/inbox.md")
        self.assertRegex(result["review_id"], r"^[0-9a-f]{16}$")
        self.assertIn(
            "Check this",
            (root / "reviews" / "inbox.md").read_text(encoding="utf-8"),
        )

    def test_resolve_review_marks_inbox_and_appends_resolved(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        reviews = root / "reviews"
        reviews.mkdir(parents=True)
        (reviews / "inbox.md").write_text(
            "# Review Inbox\n\n## Check this\n\n- Status: unresolved\n- Context: Needs decision.\n",
            encoding="utf-8",
        )
        vault = Vault(root, write_enabled=True)

        result = vault.resolve_review(title="Check this", resolution="Handled in wiki.")

        self.assertEqual(result["path"], "reviews/resolved.md")
        self.assertIn("Status: resolved", (reviews / "inbox.md").read_text(encoding="utf-8"))
        self.assertIn("Handled in wiki.", (reviews / "resolved.md").read_text(encoding="utf-8"))

    def test_resolve_review_targets_one_timestamped_review_block(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)
        vault.append_review(title="Keep unresolved", content="First decision.")
        vault.append_review(title="Resolve this", content="Second decision.")

        vault.resolve_review(title="Resolve this", resolution="No memory needed.")

        inbox_text = (root / "reviews" / "inbox.md").read_text(encoding="utf-8")
        first_block, second_block = inbox_text.split("## ")[1:]
        self.assertIn("Keep unresolved", first_block)
        self.assertIn("Status: unresolved", first_block)
        self.assertIn("Resolve this", second_block)
        self.assertIn("Status: resolved", second_block)
        self.assertIn("Resolution: No memory needed.", second_block)

    def test_resolve_review_rejects_stale_identity_without_mutation(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        vault = Vault(root, write_enabled=True)
        review = vault.append_review(title="Identity bound", content="Needs decision.")
        before = (root / "reviews" / "inbox.md").read_text(encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "review id does not match"):
            vault.resolve_review(
                title="Identity bound",
                review_id="0" * 16,
                resolution="Must not apply.",
            )

        self.assertEqual(
            (root / "reviews" / "inbox.md").read_text(encoding="utf-8"),
            before,
        )
        vault.resolve_review(
            title="Identity bound",
            review_id=review["review_id"],
            resolution="Applied to the selected item.",
        )
