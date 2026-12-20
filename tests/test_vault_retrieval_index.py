"""Focused regression tests: retrieval index."""

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class VaultRetrievalIndexTests(VaultTestCase):
    def test_hybrid_search_falls_back_to_lexical_when_openai_disabled(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")

        result = Vault(root).hybrid_search_wiki("alpha")

        self.assertEqual(result["mode"], "lexical_only")
        self.assertEqual(result["results"][0]["path"], "wiki/concepts/alpha.md")

    def test_reciprocal_rank_fusion_rewards_multiple_signals(self):
        from second_brain_mcp.server import Vault

        fused = Vault._reciprocal_rank_fusion(
            [
                ("semantic", [{"path": "semantic-only"}, {"path": "both"}], 1.0),
                ("lexical", [{"path": "both"}], 1.0),
            ],
            key="path",
            rank_constant=1,
        )

        self.assertEqual(fused["both"]["rank_signals"], ["semantic", "lexical"])
        self.assertGreater(fused["both"]["score"], fused["semantic-only"]["score"])

    def test_hybrid_search_uses_rrf_to_boost_cross_signal_matches(self):
        from second_brain_mcp.server import Vault

        class RankingVault(Vault):
            def search_wiki(self, query):
                return [
                    {"path": "wiki/projects/both.md", "title": "Both", "score": 1, "snippets": [{"line": 1, "text": "lexical"}]},
                ]

            def semantic_search_wiki(self, query, limit=10):
                return [
                    {"path": "wiki/projects/semantic-only.md", "title": "Semantic Only", "snippet": "semantic", "score": 0.99},
                    {"path": "wiki/projects/both.md", "title": "Both", "snippet": "semantic both", "score": 0.01},
                ]

        _temp_dir, root = self.make_root()
        result = RankingVault(root, openai_enabled=True, openai_client=FakeOpenAIClient()).hybrid_search_wiki("alpha", limit=2)

        self.assertEqual(result["results"][0]["path"], "wiki/projects/both.md")
        self.assertEqual(result["results"][0]["rank_signals"], ["semantic", "lexical"])
        self.assertGreater(result["results"][0]["score"], result["results"][1]["score"])

    def test_hybrid_search_demotes_log_pages_below_canonical_pages(self):
        from second_brain_mcp.server import Vault

        class RankingVault(Vault):
            def search_wiki(self, query):
                return [
                    {"path": "wiki/log.md", "title": "Log", "score": 10, "snippets": [{"line": 1, "text": "memory operation"}]},
                    {"path": "wiki/projects/metrics.md", "title": "Metrics", "score": 9, "snippets": [{"line": 1, "text": "memory operation"}]},
                ]

            def semantic_search_wiki(self, query, limit=10):
                return [
                    {"path": "wiki/log.md", "title": "Log", "snippet": "memory operation", "score": 0.99},
                    {"path": "wiki/projects/metrics.md", "title": "Metrics", "snippet": "memory operation", "score": 0.98},
                ]

            def _page_metadata(self, rel_path):
                if rel_path == "wiki/log.md":
                    return {"path": rel_path, "title": "Log", "page_type": "log"}
                return {"path": rel_path, "title": "Metrics", "page_type": "project"}

        _temp_dir, root = self.make_root()
        result = RankingVault(root, openai_enabled=True, openai_client=FakeOpenAIClient()).hybrid_search_wiki(
            "memory operation status",
            limit=2,
        )

        self.assertEqual(result["results"][0]["path"], "wiki/projects/metrics.md")
        self.assertIn("demoted_artifact", result["results"][1]["rank_signals"])

    def test_recall_context_combines_semantic_lexical_and_recent_signals(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "concepts").mkdir(parents=True)
        project = root / "wiki" / "projects" / "alpha-project.md"
        concept = root / "wiki" / "concepts" / "beta-concept.md"
        project.write_text(
            "---\n"
            "title: Alpha Project\n"
            "type: project\n"
            "status: active\n"
            "privacy: personal\n"
            "---\n\n"
            "# Alpha Project\n"
            "Alpha launch plan.\n",
            encoding="utf-8",
        )
        concept.write_text(
            "---\n"
            "title: Beta Concept\n"
            "type: concept\n"
            "status: active\n"
            "privacy: personal\n"
            "---\n\n"
            "# Beta Concept\n"
            "Beta note.\n",
            encoding="utf-8",
        )
        vault = Vault(root, openai_enabled=True, openai_client=FakeOpenAIClient())
        vault.reindex_embeddings()

        result = vault.recall_context(
            "alpha launch",
            page_types=["project"],
            limit=3,
            mode="balanced",
        )

        self.assertEqual(result["mode"], "hybrid")
        self.assertEqual(result["mode_used"], "balanced")
        self.assertEqual(result["recommended_context"][0]["path"], "wiki/projects/alpha-project.md")
        self.assertEqual(result["recommended_context"][0]["page_type"], "project")
        self.assertIn("semantic", result["recommended_context"][0]["reason"])
        self.assertTrue(all(item["page_type"] == "project" for item in result["recommended_context"]))

    def test_recall_context_does_not_write_empty_embedding_cache(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        vault = Vault(root, openai_enabled=True, openai_client=FakeOpenAIClient())

        result = vault.recall_context("alpha")

        self.assertFalse((root / ".second-brain-cache" / "embeddings.sqlite3").exists())
        self.assertIn("semantic_cache_empty", result["missing_signals"])
        self.assertEqual(result["recommended_context"][0]["path"], "wiki/concepts/alpha.md")

    def test_wiki_retrieval_chunks_split_by_headings(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        page = root / "wiki" / "projects" / "alpha.md"
        page.write_text(
            "---\ntitle: Alpha\ntype: project\nstatus: active\nprivacy: personal\n---\n\n"
            "# Alpha\n\nIntro paragraph.\n\n## Deployment\n\nDeploy with OpenClaw.\n\n## Risks\n\nWatch stale memory.",
            encoding="utf-8",
        )

        chunks = Vault(root)._wiki_retrieval_chunks()

        self.assertEqual([chunk["heading"] for chunk in chunks], ["Alpha", "Deployment", "Risks"])
        self.assertEqual([chunk["ordinal"] for chunk in chunks], [0, 1, 2])
        self.assertTrue(all(chunk["path"] == "wiki/projects/alpha.md" for chunk in chunks))
        self.assertIn("Deploy with OpenClaw", chunks[1]["text"])

    def test_wiki_retrieval_chunk_id_is_stable_when_earlier_heading_is_inserted(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        page = root / "wiki" / "projects" / "alpha.md"
        page.write_text(
            "---\ntitle: Alpha\ntype: project\nstatus: active\nprivacy: personal\n---\n\n"
            "# Alpha\n\nIntro paragraph.\n\n## Deployment\n\nDeploy with OpenClaw.\n\n## Risks\n\nWatch stale memory.",
            encoding="utf-8",
        )
        before = {
            chunk["heading"]: chunk
            for chunk in Vault(root)._wiki_retrieval_chunks()
        }

        page.write_text(
            "---\ntitle: Alpha\ntype: project\nstatus: active\nprivacy: personal\n---\n\n"
            "# Alpha\n\nIntro paragraph.\n\n## New Context\n\nInserted earlier note.\n\n"
            "## Deployment\n\nDeploy with OpenClaw.\n\n## Risks\n\nWatch stale memory.",
            encoding="utf-8",
        )
        after = {
            chunk["heading"]: chunk
            for chunk in Vault(root)._wiki_retrieval_chunks()
        }

        self.assertEqual(after["Deployment"]["ordinal"], before["Deployment"]["ordinal"] + 1)
        self.assertEqual(after["Deployment"]["chunk_id"], before["Deployment"]["chunk_id"])
        self.assertEqual(after["Deployment"]["embedding_hash"], before["Deployment"]["embedding_hash"])

    def test_wiki_retrieval_chunk_id_does_not_collide_on_colon_boundaries(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "projects" / "alpha.md").write_text(
            "# Alpha\n\n## A\n\nB:C\n\n## A:B\n\nC",
            encoding="utf-8",
        )

        chunks = [
            chunk
            for chunk in Vault(root)._wiki_retrieval_chunks()
            if chunk["heading"] in {"A", "A:B"}
        ]

        self.assertEqual(len(chunks), 2)
        self.assertEqual(len({chunk["chunk_id"] for chunk in chunks}), 2)
        self.assertEqual(Vault(root).rebuild_retrieval_index()["chunks"], 2)

    def test_rebuild_retrieval_index_creates_documents_chunks_and_fts(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "projects" / "alpha.md").write_text(
            "# Alpha\n\nAlpha deploy note.\n\n## Telegram\n\nTelegram write policy.",
            encoding="utf-8",
        )

        result = Vault(root).rebuild_retrieval_index()

        self.assertEqual(result["documents"], 1)
        self.assertEqual(result["chunks"], 2)
        db_path = root / ".second-brain-cache" / "retrieval.sqlite3"
        self.assertTrue(db_path.exists())
        with sqlite3.connect(db_path) as conn:
            documents = conn.execute("SELECT count(*) FROM documents").fetchone()[0]
            chunks = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
            fts = conn.execute("SELECT count(*) FROM chunk_fts").fetchone()[0]
        self.assertEqual(documents, 1)
        self.assertEqual(chunks, 2)
        self.assertEqual(fts, 2)

    def test_rebuild_retrieval_index_isolates_all_raw_sources_from_default_recall(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "raw" / "sources").mkdir(parents=True)
        (root / "raw" / "sources" / "article.md").write_text(
            "---\n"
            "title: Imported Article\n"
            "type: raw-source\n"
            "privacy: personal\n"
            "created: 2026-07-08\n"
            "updated: 2026-07-08\n"
            "---\n\n"
            "# Imported Article\n\n"
            "The distinctive article-only phrase is quartz telemetry horizon.\n",
            encoding="utf-8",
        )
        (root / "raw" / "inbox").mkdir(parents=True)
        (root / "raw" / "inbox" / "private.md").write_text(
            "---\n"
            "title: Private Import\n"
            "type: raw-source\n"
            "privacy: sensitive\n"
            "created: 2026-07-08\n"
            "updated: 2026-07-08\n"
            "---\n\n"
            "# Private Import\n\n"
            "The private-only phrase is amber vault marker.\n",
            encoding="utf-8",
        )

        result = Vault(root).rebuild_retrieval_index()

        self.assertEqual(result["documents"], 0)
        self.assertEqual(Vault(root).search_wiki("quartz telemetry horizon"), [])
        self.assertEqual(
            Vault(root).search_sources("quartz telemetry horizon")[0]["path"],
            "raw/sources/article.md",
        )
        self.assertEqual(Vault(root).search_wiki("amber vault marker"), [])

    def test_rebuild_retrieval_index_stores_lifecycle_metadata(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / "wiki" / "decisions" / "current-policy.md").write_text(
            "---\n"
            "title: Billing Gateway Policy\n"
            "type: decision\n"
            "status: active\n"
            "privacy: personal\n"
            "valid_from: 2026-01-02\n"
            "valid_until: 2026-12-31\n"
            "supersedes: wiki/decisions/legacy-policy.md\n"
            "superseded_by: \n"
            "---\n\n"
            "# Billing Gateway Policy\n\n"
            "Billing requests use gateway endpoint v2.",
            encoding="utf-8",
        )

        Vault(root).rebuild_retrieval_index()

        db_path = root / ".second-brain-cache" / "retrieval.sqlite3"
        with sqlite3.connect(db_path) as conn:
            row = conn.execute(
                """
                SELECT valid_from, valid_until, supersedes, superseded_by
                FROM documents
                WHERE path = ?
                """,
                ("wiki/decisions/current-policy.md",),
            ).fetchone()

        self.assertEqual(
            row,
            (
                "2026-01-02",
                "2026-12-31",
                "wiki/decisions/legacy-policy.md",
                "",
            ),
        )

    def test_rebuild_retrieval_index_extracts_entities_and_links(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / "wiki" / "decisions" / "openclaw.md").write_text(
            "---\ntitle: Clover OpenClaw Gateway and SQLite Storage\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Clover OpenClaw Gateway and SQLite Storage\n\n"
            "The Clover demo sends Telegram writes to Second Brain without manual confirmation. "
            "Safety relies on allowlist validation and audit records.",
            encoding="utf-8",
        )

        result = Vault(root).rebuild_retrieval_index()

        self.assertEqual(result["entities"], 6)
        db_path = root / ".second-brain-cache" / "retrieval.sqlite3"
        with sqlite3.connect(db_path) as conn:
            entity_names = {
                row[0]
                for row in conn.execute("SELECT canonical_name FROM entities")
            }
            linked = conn.execute(
                "SELECT count(*) FROM entity_links WHERE path = ?",
                ("wiki/decisions/openclaw.md",),
            ).fetchone()[0]
        self.assertIn("telegram writes", entity_names)
        self.assertIn("confirmation policy", entity_names)
        self.assertIn("safety controls", entity_names)
        self.assertGreaterEqual(linked, 3)
