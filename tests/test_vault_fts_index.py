"""Focused regression tests: fts index."""

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class VaultFtsIndexTests(VaultTestCase):
    def test_search_wiki_uses_chunk_fts_snippet_when_index_exists(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "projects" / "alpha.md").write_text(
            "# Alpha\n\nGeneral note.\n\n## Telegram\n\nNo confirmation write policy lives here.",
            encoding="utf-8",
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        results = vault.search_wiki("confirmation policy")

        self.assertEqual(results[0]["path"], "wiki/projects/alpha.md")
        self.assertIn("Telegram", results[0]["snippets"][0]["text"])
        self.assertIn("confirmation", results[0]["snippets"][0]["text"])

    def test_search_wiki_expands_chunk_fts_snippet_to_adjacent_context(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "projects" / "alpha.md").write_text(
            "# Alpha\n\n"
            "Intro note.\n\n"
            "## Decision\n\n"
            "The blue cache token may be rotated during maintenance.\n\n"
            "## Constraint\n\n"
            "Only after the operator verifies the rollback checkpoint.\n",
            encoding="utf-8",
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        results = vault.search_wiki("blue cache token")

        self.assertEqual(results[0]["path"], "wiki/projects/alpha.md")
        self.assertIn("blue cache token", results[0]["snippets"][0]["text"])
        self.assertIn("Only after the operator verifies", results[0]["snippets"][0]["text"])

    def test_search_wiki_falls_back_when_retrieval_index_is_stale(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        alpha = root / "wiki" / "projects" / "alpha.md"
        alpha.write_text("# Alpha\n\nStale alpha content.", encoding="utf-8")
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        alpha.unlink()
        (root / "wiki" / "projects" / "beta.md").write_text(
            "# Beta\n\nBrandnewtoken live content.",
            encoding="utf-8",
        )

        self.assertEqual(vault.search_wiki("alpha"), [])
        self.assertEqual(vault.search_wiki("brandnewtoken")[0]["path"], "wiki/projects/beta.md")
        self.assertEqual(vault.recall_context("alpha", include_recent=False)["recommended_context"], [])

    def test_recall_context_refreshes_index_before_lexical_fts(self):
        from second_brain_mcp.server import Vault

        class RecordingVault(Vault):
            saw_stale_fts = False

            def _search_wiki_fts(self, query, limit=50):
                path = self._retrieval_db_path()
                if path.exists():
                    with sqlite3.connect(path) as conn:
                        self._ensure_retrieval_schema(conn)
                        if not self._retrieval_index_is_fresh(conn):
                            self.saw_stale_fts = True
                return super()._search_wiki_fts(query, limit)

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        alpha = root / "wiki" / "projects" / "alpha.md"
        alpha.write_text("# Alpha\n\nInitial alpha content.", encoding="utf-8")
        vault = RecordingVault(root)
        vault.rebuild_retrieval_index()
        alpha.write_text("# Alpha\n\nChanged alpha content.", encoding="utf-8")

        vault.recall_context("alpha", include_recent=False)

        self.assertFalse(vault.saw_stale_fts)

    def test_retrieval_index_freshness_requires_chunk_identity_version(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "projects" / "alpha.md").write_text("# Alpha\n\nAlpha note.", encoding="utf-8")
        vault = Vault(root)
        vault.rebuild_retrieval_index()
        db_path = root / ".second-brain-cache" / "retrieval.sqlite3"

        with sqlite3.connect(db_path) as conn:
            self.assertTrue(vault._retrieval_index_is_fresh(conn))
            conn.execute("DELETE FROM index_metadata WHERE key = ?", ("chunk_identity_version",))

        with sqlite3.connect(db_path) as conn:
            self.assertFalse(vault._retrieval_index_is_fresh(conn))

    def test_rebuild_retrieval_index_migrates_legacy_embedding_chunk_ids(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "projects" / "alpha.md").write_text(
            "# Alpha\n\nIntro note.\n\n## Details\n\nStable body.",
            encoding="utf-8",
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()
        db_path = root / ".second-brain-cache" / "retrieval.sqlite3"
        with sqlite3.connect(db_path) as conn:
            chunk_id, embedding_hash = conn.execute(
                "SELECT chunk_id, embedding_hash FROM chunks WHERE heading = ?",
                ("Details",),
            ).fetchone()
            conn.execute(
                """
                INSERT INTO chunk_embeddings (
                    chunk_id, content_hash, provider, space_id, model,
                    dimensions, embedding_blob, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "legacy-ordinal-chunk-id",
                    embedding_hash,
                    "legacy",
                    "legacy-unknown",
                    "text-embedding-3-small",
                    512,
                    b"legacy",
                    "legacy",
                ),
            )

        vault.rebuild_retrieval_index()

        with sqlite3.connect(db_path) as conn:
            rows = conn.execute(
                "SELECT chunk_id, content_hash, embedding_blob FROM chunk_embeddings WHERE model = ? AND dimensions = ?",
                ("text-embedding-3-small", 512),
            ).fetchall()
        self.assertEqual(rows, [(chunk_id, embedding_hash, b"legacy")])

    def test_search_wiki_fts_handles_natural_language_question_terms(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "projects" / "alpha.md").write_text(
            "# Alpha\n\nFrobnicate deployment policy lives here.",
            encoding="utf-8",
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        results = vault.search_wiki("How frobnicate?")

        self.assertEqual(results[0]["path"], "wiki/projects/alpha.md")

    def test_reindex_embeddings_populates_chunk_embeddings(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "projects" / "alpha.md").write_text(
            "# Alpha\n\nAlpha note.\n\n## Beta\n\nBeta note.",
            encoding="utf-8",
        )
        vault = Vault(root, openai_enabled=True, openai_client=FakeOpenAIClient())

        result = vault.reindex_embeddings()

        self.assertEqual(result["indexed"], 2)
        with sqlite3.connect(root / ".second-brain-cache" / "retrieval.sqlite3") as conn:
            rows = conn.execute("SELECT count(*), min(length(embedding_blob)), max(length(embedding_blob)) FROM chunk_embeddings").fetchone()
        self.assertEqual(rows, (2, 1536 * 4, 1536 * 4))

    def test_reindex_embeddings_reports_failed_chunks_and_writes_successes(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "projects" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        (root / "wiki" / "projects" / "beta.md").write_text("# Beta\nBeta note.\n", encoding="utf-8")
        vault = Vault(root, openai_enabled=True, openai_client=FailingBetaEmbeddingOpenAIClient())

        result = vault.reindex_embeddings()

        self.assertEqual(result["updated"], 1)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["remaining"], 1)
        self.assertEqual(result["failures"][0]["path"], "wiki/projects/beta.md")
        with sqlite3.connect(root / ".second-brain-cache" / "retrieval.sqlite3") as conn:
            embedded_paths = [
                row[0]
                for row in conn.execute(
                    "SELECT chunks.path FROM chunk_embeddings JOIN chunks ON chunks.chunk_id = chunk_embeddings.chunk_id ORDER BY chunks.path"
                )
            ]
        self.assertEqual(embedded_paths, ["wiki/projects/alpha.md"])

    def test_reindex_embeddings_invalidates_when_page_title_changes(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        page = root / "wiki" / "projects" / "alpha.md"
        page.write_text("# Alpha\n\nIntro note.\n\n## Details\n\nStable body.", encoding="utf-8")
        client = FakeOpenAIClient()
        vault = Vault(root, openai_enabled=True, openai_client=client)
        vault.reindex_embeddings()

        page.write_text("# Gamma\n\nIntro note.\n\n## Details\n\nStable body.", encoding="utf-8")
        result = vault.reindex_embeddings()

        self.assertEqual(result["updated"], 2)
        self.assertIn("Gamma\nDetails\nStable body.", client.embedding_calls[-1][0])

    def test_reindex_embeddings_reuses_later_chunks_after_middle_section_insert(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        page = root / "wiki" / "projects" / "alpha.md"
        page.write_text("# Alpha\n\nIntro note.\n\n## Details\n\nStable body.", encoding="utf-8")
        client = FakeOpenAIClient()
        vault = Vault(root, openai_enabled=True, openai_client=client)
        vault.reindex_embeddings()

        page.write_text(
            "# Alpha\n\nIntro note.\n\n## New Context\n\nInserted body.\n\n## Details\n\nStable body.",
            encoding="utf-8",
        )
        result = vault.reindex_embeddings()

        self.assertEqual(result["updated"], 1)
        self.assertEqual(client.embedding_calls[-1][0], "Alpha\nNew Context\nInserted body.")

    def test_reindex_embeddings_invalidates_when_heading_or_body_changes(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        page = root / "wiki" / "projects" / "alpha.md"
        page.write_text("# Alpha\n\nIntro note.\n\n## Details\n\nStable body.", encoding="utf-8")
        client = FakeOpenAIClient()
        vault = Vault(root, openai_enabled=True, openai_client=client)
        vault.reindex_embeddings()

        page.write_text("# Alpha\n\nIntro note.\n\n## Deployment Details\n\nStable body.", encoding="utf-8")
        heading_result = vault.reindex_embeddings()
        heading_embedding_text = client.embedding_calls[-1][0]

        page.write_text("# Alpha\n\nIntro note.\n\n## Deployment Details\n\nChanged body.", encoding="utf-8")
        body_result = vault.reindex_embeddings()
        body_embedding_text = client.embedding_calls[-1][0]

        self.assertEqual(heading_result["updated"], 1)
        self.assertIn("Alpha\nDeployment Details\nStable body.", heading_embedding_text)
        self.assertEqual(body_result["updated"], 1)
        self.assertIn("Alpha\nDeployment Details\nChanged body.", body_embedding_text)

    def test_semantic_search_reindexes_missing_embeddings_after_stale_index_rebuild(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "projects" / "alpha.md").write_text("# Alpha\n\nAlpha note.", encoding="utf-8")
        vault = Vault(root, openai_enabled=True, openai_client=FakeOpenAIClient())
        vault.reindex_embeddings()
        (root / "wiki" / "projects" / "beta.md").write_text("# Beta\n\nBeta note.", encoding="utf-8")

        results = vault.semantic_search_wiki("beta", limit=1)

        self.assertEqual(results[0]["path"], "wiki/projects/beta.md")
        with sqlite3.connect(root / ".second-brain-cache" / "retrieval.sqlite3") as conn:
            embedded = conn.execute("SELECT count(*) FROM chunk_embeddings").fetchone()[0]
        self.assertEqual(embedded, 2)

    def test_semantic_search_reindexes_after_embedding_hash_schema_upgrade(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "projects" / "beta.md").write_text("# Beta\n\nBeta note.", encoding="utf-8")
        vault = Vault(root, openai_enabled=True, openai_client=FakeOpenAIClient())
        vault.reindex_embeddings()
        with sqlite3.connect(root / ".second-brain-cache" / "retrieval.sqlite3") as conn:
            conn.execute("UPDATE chunks SET embedding_hash = ''")

        results = vault.semantic_search_wiki("beta", limit=1)

        self.assertEqual(results[0]["path"], "wiki/projects/beta.md")
        with sqlite3.connect(root / ".second-brain-cache" / "retrieval.sqlite3") as conn:
            valid = conn.execute(
                """
                SELECT count(*)
                FROM chunk_embeddings
                JOIN chunks ON chunks.chunk_id = chunk_embeddings.chunk_id
                 AND chunks.embedding_hash = chunk_embeddings.content_hash
                """
            ).fetchone()[0]
        self.assertEqual(valid, 1)
