"""Focused regression tests: boundaries."""

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class VaultBoundaryTests(VaultTestCase):
    def test_retrieval_meta_page_fix_signal_respects_word_boundaries(self):
        from second_brain_mcp import retrieval

        billing_lifecycle_fixture = {
            "path": "tests/evals/lifecycle-eval-fixtures-billing.md",
            "title": "Billing lifecycle policy",
            "page_type": "decision",
        }

        self.assertFalse(retrieval.is_meta_context_page(billing_lifecycle_fixture))
        for title in ("Fix release gate", "Fixed release gate", "Fixes release gate", "Fixing release gate", "Bugfix release gate"):
            with self.subTest(title=title):
                self.assertTrue(
                    retrieval.is_meta_context_page(
                        {"path": "wiki/decisions/release-gate.md", "title": title, "page_type": "decision"}
                    )
                )

    def test_review_boundary_helpers_preserve_vault_compatibility(self):
        from second_brain_mcp import reviews
        from second_brain_mcp.server import Vault

        heading = "[open] Review Alpha"
        block = "\n".join(
            [
                "## [open] Review Alpha",
                "- Status: open",
                "- Privacy: personal",
                "- Context: Needs a durable decision.",
                "- Preserve this bullet.",
                "Freeform follow-up note.",
            ]
        )

        self.assertEqual(reviews.review_heading_title(heading), Vault._review_heading_title(heading))
        self.assertEqual(reviews.review_block_content(block), Vault._review_block_content(block))
        self.assertEqual(
            reviews.review_block_content(block),
            "Needs a durable decision.\nPreserve this bullet.\nFreeform follow-up note.",
        )

    def test_memory_path_boundary_helpers_preserve_vault_compatibility(self):
        from second_brain_mcp import memory_paths
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        existing = root / "wiki" / "2026-07-01-alpha.md"
        existing.write_text("# Alpha\n", encoding="utf-8")

        self.assertEqual(memory_paths.slugify("Alpha: Durable Memory!"), Vault._slugify("Alpha: Durable Memory!"))
        self.assertEqual(
            memory_paths.wikilink_for("wiki/projects/alpha.md", "Alpha"),
            Vault._wikilink_for("wiki/projects/alpha.md", "Alpha"),
        )
        self.assertEqual(
            memory_paths.infer_page_type("wiki/projects/alpha.md"),
            Vault._infer_page_type("wiki/projects/alpha.md"),
        )
        self.assertEqual(
            memory_paths.parse_date_prefix("2026-07-01-alpha.md"),
            Vault._parse_date_prefix("2026-07-01-alpha.md"),
        )
        self.assertEqual(memory_paths.link_key("  Alpha   Memory  "), Vault._link_key("  Alpha   Memory  "))
        self.assertEqual(memory_paths.available_path(existing), Vault._available_path(existing))
        self.assertEqual(memory_paths.available_path(existing).name, "2026-07-01-alpha-2.md")

    def test_memory_path_wikilink_targets_preserve_vault_compatibility(self):
        from second_brain_mcp import memory_paths
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        project = root / "wiki" / "projects" / "alpha-project.md"
        decision = root / "wiki" / "decisions" / "2026-07-01-beta.md"
        project.parent.mkdir(parents=True)
        decision.parent.mkdir(parents=True)
        project.write_text("# Alpha Project\n\nBody\n", encoding="utf-8")
        decision.write_text("No heading body\n", encoding="utf-8")
        pages = [project, decision]

        targets = memory_paths.wikilink_targets(root, pages)

        self.assertEqual(targets, Vault(root)._wikilink_targets(pages))
        self.assertEqual(targets["alpha project"], "wiki/projects/alpha-project.md")
        self.assertEqual(targets["decisions/2026-07-01-beta"], "wiki/decisions/2026-07-01-beta.md")

    def test_markdown_boundary_helpers_preserve_vault_compatibility(self):
        from second_brain_mcp import markdown
        from second_brain_mcp.server import Vault

        page = Path("/tmp/2026-07-01-alpha_memory.md")
        lines = ["---", "type: project", "---", "", "# Explicit Alpha", "Body"]
        body = "# Heading\n\nFirst useful sentence.\n\nSecond useful sentence."
        facts = "- First fact\n* Second fact\nThird fact\nFourth fact\nFifth fact\nSixth ignored fact"

        self.assertEqual(markdown.title(lines, page), Vault._title(lines, page))
        self.assertEqual(markdown.first_snippet(body), Vault._first_snippet(body))
        self.assertEqual(markdown.extract_facts(facts), Vault._extract_facts(facts))
        self.assertEqual(markdown.title(["No heading"], page), "2026 07 01 Alpha Memory")
        self.assertEqual(markdown.first_snippet(body), "First useful sentence.")
        self.assertEqual(
            markdown.extract_facts(facts),
            ["First fact", "Second fact", "Third fact", "Fourth fact", "Fifth fact"],
        )

    def test_retrieval_boundary_helpers_preserve_vault_compatibility(self):
        from second_brain_mcp import retrieval
        from second_brain_mcp.server import Vault

        embedding = [1.0, -2.5, 3.25]
        blob = retrieval.embedding_to_blob(embedding)
        self.assertEqual(blob, Vault._embedding_to_blob(embedding))
        self.assertEqual(retrieval.embedding_from_blob(blob, 3), Vault._embedding_from_blob(blob, 3))
        self.assertEqual(retrieval.cosine_similarity([1.0, 0.0], [0.5, 0.5]), Vault._cosine_similarity([1.0, 0.0], [0.5, 0.5]))

        ranked_sources = [
            ("semantic", [{"path": "semantic-only"}, {"path": "both"}, {"path": "both"}], 1.0),
            ("lexical", [{"path": "both"}], 1.5),
        ]
        self.assertEqual(
            retrieval.reciprocal_rank_fusion(ranked_sources, key="path", rank_constant=1),
            Vault._reciprocal_rank_fusion(ranked_sources, key="path", rank_constant=1),
        )
        self.assertEqual(retrieval.search_terms("How does retrieval retrieval_v2 work?"), Vault._search_terms("How does retrieval retrieval_v2 work?"))
        self.assertEqual(retrieval.fts_query("How does retrieval work?"), Vault._fts_query("How does retrieval work?"))

        page = {
            "path": "wiki/projects/alpha.md",
            "title": "Alpha",
            "page_type": "project",
            "status": "active",
            "privacy": "personal",
            "valid_from": "2026-01-01",
        }
        chunk = retrieval.build_retrieval_chunk(page, 2, "Deploy", "\nBody\n\n\nMore\n")
        self.assertEqual(chunk, Vault._build_retrieval_chunk(page, 2, "Deploy", "\nBody\n\n\nMore\n"))
        self.assertEqual(retrieval.chunk_fts_text(chunk), Vault._chunk_fts_text(chunk))

        metadata = {
            "path": "wiki/decisions/demo-ranking-policy.md",
            "title": "Clover Ranking Policy for Meta Retrieval Pages",
            "page_type": "decision",
            "valid_until": "2026-01-01",
        }
        self.assertEqual(retrieval.query_requests_meta_context("retrieval ranking review"), Vault._query_requests_meta_context("retrieval ranking review"))
        self.assertEqual(retrieval.is_meta_context_page(metadata), Vault._is_meta_context_page(metadata))
        self.assertEqual(retrieval.has_lifecycle_metadata(metadata), Vault._has_lifecycle_metadata(metadata))
        self.assertEqual(retrieval.query_requests_historical_context("what was previous guidance"), Vault._query_requests_historical_context("what was previous guidance"))
        self.assertEqual(retrieval.lifecycle_state(metadata), Vault._lifecycle_state(metadata))
        self.assertEqual(retrieval.apply_lifecycle_rank(1.0, ["semantic"], metadata, "what was previous guidance"), Vault(root=Path("/tmp"))._apply_lifecycle_rank(1.0, ["semantic"], metadata, "what was previous guidance"))
        self.assertEqual(retrieval.apply_status_rank(1.0, ["semantic"], {"status": "blocked"}, "current status"), Vault(root=Path("/tmp"))._apply_status_rank(1.0, ["semantic"], {"status": "blocked"}, "current status"))

    def test_cosine_similarity_reuses_query_norm_and_preserves_vector_edges(self):
        from second_brain_mcp import retrieval

        cases = [
            ("equal dimensions", [3.0, 4.0], [3.0, 4.0], 5.0, 1.0),
            ("candidate longer", [3.0, 4.0], [3.0, 4.0, 12.0], 5.0, 1.0),
            # The full query norm must be ignored when legacy behavior truncates it.
            ("query longer", [3.0, 4.0, 9.0], [3.0, 4.0], 10.0, 1.0),
            ("zero query", [0.0, 0.0], [1.0, 0.0], 0.0, 0.0),
            ("empty query", [], [1.0], 0.0, 0.0),
            ("empty candidate", [1.0], [], 1.0, 0.0),
        ]
        for name, query, candidate, query_norm, expected in cases:
            with self.subTest(name=name):
                self.assertAlmostEqual(
                    retrieval.cosine_similarity(
                        query,
                        candidate,
                        left_norm=query_norm,
                    ),
                    expected,
                )

        self.assertAlmostEqual(
            retrieval.cosine_similarity([1.0, 2.0], [2.0, 1.0]),
            0.8,
        )

    def test_retrieval_boundary_helpers_have_golden_behavior(self):
        from second_brain_mcp import retrieval

        self.assertEqual(retrieval.embedding_to_blob([1.0, -2.5, 3.25]).hex(), "0000803f000020c000005040")
        self.assertEqual(retrieval.embedding_from_blob(bytes.fromhex("0000803f000020c000005040"), 3), [1.0, -2.5, 3.25])
        self.assertEqual(retrieval.search_terms("How does retrieval retrieval_v2 work?"), ["retrieval", "retrieval_v2", "work"])
        self.assertEqual(retrieval.fts_query("How does retrieval work?"), "retrieval OR work")

        fused = retrieval.reciprocal_rank_fusion(
            [
                ("semantic", [{"path": "semantic-only"}, {"path": "both"}, {"path": "both"}], 1.0),
                ("lexical", [{"path": "both"}], 1.5),
            ],
            rank_constant=1,
        )
        self.assertEqual(fused["semantic-only"]["score"], 0.5)
        self.assertAlmostEqual(fused["both"]["score"], (1.0 / 3.0) + 0.75)
        self.assertEqual(fused["both"]["rank_signals"], ["semantic", "lexical"])

        page = {
            "path": "wiki/projects/alpha.md",
            "title": "Alpha",
            "page_type": "project",
            "status": "active",
            "privacy": "personal",
            "valid_from": "2026-01-01",
        }
        chunk = retrieval.build_retrieval_chunk(page, 2, "Deploy", "\nBody\n\n\nMore\n")
        self.assertEqual(chunk["chunk_id"], "a35856569eb6b0d7bce6a41dddcc248074309d394a4a66ad73f87114fea1ff58")
        self.assertEqual(chunk["content_hash"], "5d1699af296349c235b5a26905aa3bb3cf3ad90fb89261d5b3bf1edba3d86f54")
        self.assertEqual(chunk["embedding_hash"], "8a94dcd213cbcf4818c26e0beef1cbd6783c89825b0da8f713ad0f29e54a0e46")
        self.assertEqual(chunk["embedding_text"], "Alpha\nDeploy\nBody\n\nMore")
        self.assertEqual(retrieval.chunk_fts_text(chunk), "Body\n\nMore\nvalid_from 2026-01-01\ncurrent valid")
        self.assertEqual(retrieval.query_requests_status_context("why is it blocked?"), "blocked")
        self.assertEqual(retrieval.query_requests_status_context("current active policy"), "active")
        self.assertEqual(retrieval.query_requests_status_context("current policy"), "active")
        self.assertEqual(retrieval.apply_status_rank(1.0, ["semantic"], {"status": "active"}, "current policy"), (1.35, ["semantic", "status"]))
        self.assertEqual(retrieval.apply_status_rank(1.0, ["semantic"], {"status": "active"}, "policy"), (1.0, ["semantic"]))
        self.assertEqual(retrieval.apply_status_rank(1.0, ["semantic"], {"status": "blocked"}, "current policy"), (0.45, ["semantic", "status"]))
        self.assertEqual(retrieval.apply_status_rank(1.0, ["semantic"], {"status": "blocked"}, "why is it blocked?"), (1.35, ["semantic", "status"]))
        self.assertEqual(retrieval.apply_status_rank(1.0, ["semantic"], {"status": "done"}, "current policy"), (1.0, ["semantic"]))

    def test_server_boundary_exposes_retrieval_constants_after_extraction(self):
        from second_brain_mcp import retrieval
        from second_brain_mcp.server import (
            HISTORICAL_CONTEXT_TERMS,
            META_CONTEXT_TERMS,
            META_PAGE_TERMS,
            RETRIEVAL_CHUNK_ID_VERSION,
            SEARCH_STOPWORDS,
        )

        self.assertIs(SEARCH_STOPWORDS, retrieval.SEARCH_STOPWORDS)
        self.assertIs(META_CONTEXT_TERMS, retrieval.META_CONTEXT_TERMS)
        self.assertIs(META_PAGE_TERMS, retrieval.META_PAGE_TERMS)
        self.assertIs(HISTORICAL_CONTEXT_TERMS, retrieval.HISTORICAL_CONTEXT_TERMS)
        self.assertEqual(RETRIEVAL_CHUNK_ID_VERSION, retrieval.RETRIEVAL_CHUNK_ID_VERSION)

    def test_memory_capture_boundary_helpers_preserve_vault_compatibility(self):
        from second_brain_mcp import memory_capture
        from second_brain_mcp.server import Vault

        draft = {
            "title": "  Alpha Memory  ",
            "page_type": "project",
            "status": "completed",
            "confidence": 0.92,
            "summary": "  Alpha deployment target changed.  ",
            "body": "Alpha deployment target is staging.",
            "suggested_links": [" [[Wiki Index]] ", ""],
            "decision_reason": "Project context should be durable.",
            "warnings": [" verify with owner ", ""],
        }
        normalized = memory_capture.normalize_memory_draft(
            draft,
            page_type=None,
            status="active",
            clean_title=Vault._clean_title,
            clean_content=Vault._clean_content,
            validate_page_type=lambda value: Vault._validate_enum(value, memory_capture.PAGE_TYPES, "page_type"),
            normalize_status=Vault(root=Path("/tmp"))._normalize_status,
            normalize_confidence=Vault(root=Path("/tmp"))._normalize_confidence,
        )

        self.assertEqual(normalized, Vault(root=Path("/tmp"))._normalize_memory_draft(draft, None, "active"))
        self.assertEqual(memory_capture.memory_body(normalized), Vault._memory_body(normalized))

        contradiction_candidates = [{"path": "wiki/decisions/alpha.md"}]
        self.assertEqual(
            memory_capture.capture_routing_reasons(normalized, contradiction_candidates),
            Vault(root=Path("/tmp"))._capture_routing_reasons(normalized, contradiction_candidates),
        )

        duplicate_search_results = [
            {"path": "wiki/projects/alpha.md", "title": "Alpha"},
            {"path": "wiki/decisions/beta.md", "title": "Beta"},
        ]
        metadata_by_path = {
            "wiki/projects/alpha.md": {"page_type": "project"},
            "wiki/decisions/beta.md": {"page_type": "decision"},
        }
        self.assertEqual(
            memory_capture.duplicate_candidates_from_results(
                "Alpha Memory",
                "Alpha durable body",
                "project",
                duplicate_search_results,
                metadata_by_path.__getitem__,
            ),
            [{"path": "wiki/projects/alpha.md", "title": "Alpha", "reason": "related lexical match"}],
        )

        class DuplicateVault(Vault):
            def search_wiki(self, query):
                object.__setattr__(self, "last_query", query)
                return duplicate_search_results

            def _page_metadata(self, path):
                return metadata_by_path[path]

        duplicate_vault = DuplicateVault(root=Path("/tmp"))
        self.assertEqual(
            duplicate_vault._duplicate_candidates("Alpha Memory", "Alpha durable body", "project"),
            memory_capture.duplicate_candidates_from_results(
                "Alpha Memory",
                "Alpha durable body",
                "project",
                duplicate_search_results,
                metadata_by_path.__getitem__,
            ),
        )
        self.assertEqual(
            duplicate_vault.last_query,
            memory_capture.duplicate_search_query("Alpha Memory", "Alpha durable body"),
        )

        claim_text = "Alpha deployment target is production."
        self.assertEqual(memory_capture.extract_simple_claims(claim_text), Vault._claims_from_text(claim_text))
        self.assertEqual(memory_capture.claim_values_conflict("staging", "production"), Vault._claim_values_conflict("staging", "production"))

        review_kwargs = {
            "body": "Alpha deployment target is staging.\n",
            "page_type": "decision",
            "status": "active",
            "confidence": "low",
            "decision_reason": "This appears to update the deployment target.",
            "warnings": ["Needs later human review."],
            "routing_reasons": ["low_confidence", "possible_contradiction"],
            "duplicate_candidates": [{"path": "wiki/decisions/alpha.md", "reason": "related lexical match"}],
            "contradiction_candidates": [
                {
                    "path": "wiki/decisions/alpha.md",
                    "draft_claim": "Alpha deployment target is staging",
                    "canonical_claim": "Alpha deployment target is production",
                }
            ],
            "source_list": ["wiki/index.md"],
        }
        self.assertEqual(memory_capture.capture_review_content(**review_kwargs), Vault._capture_review_content(**review_kwargs))

    def test_memory_capture_boundary_helpers_have_golden_behavior(self):
        from second_brain_mcp import memory_capture

        self.assertEqual(
            memory_capture.extract_simple_claims(
                "Alpha deployment target is production. Alpha deployment target uses blue green."
            ),
            [
                {
                    "key": "alpha deployment|target",
                    "value": "is production",
                    "text": "Alpha deployment target is production",
                },
                {
                    "key": "alpha deployment|target",
                    "value": "uses blue green",
                    "text": "Alpha deployment target uses blue green",
                },
            ],
        )
        self.assertFalse(memory_capture.claim_values_conflict("production", "production cluster"))
        self.assertTrue(memory_capture.claim_values_conflict("staging", "production"))
        self.assertTrue(memory_capture.claim_values_conflict("not json", "json"))
        self.assertTrue(memory_capture.claim_values_conflict("enabled", "disabled"))
        self.assertTrue(memory_capture.claim_values_conflict("allowed", "forbidden"))
        self.assertEqual(
            memory_capture.extract_simple_claims("Alpha integration does not use JSON."),
            [
                {
                    "key": "alpha integration|use",
                    "value": "not json",
                    "text": "Alpha integration does not use JSON",
                }
            ],
        )

        review_content = memory_capture.capture_review_content(
            body="Alpha deployment target is staging.\n",
            page_type="decision",
            status="active",
            confidence="low",
            decision_reason="This appears to update the deployment target.",
            warnings=["Needs later human review."],
            routing_reasons=["low_confidence", "possible_contradiction"],
            duplicate_candidates=[{"path": "wiki/decisions/alpha.md", "reason": "related lexical match"}],
            contradiction_candidates=[
                {
                    "path": "wiki/decisions/alpha.md",
                    "draft_claim": "Alpha deployment target is staging",
                    "canonical_claim": "Alpha deployment target is production",
                }
            ],
            source_list=["wiki/index.md"],
        )
        self.assertEqual(
            review_content,
            "\n".join(
                [
                    "Routing metadata:",
                    "- Routing reasons: low_confidence, possible_contradiction",
                    "- Confidence: low",
                    "- Page type: decision",
                    "- Status: active",
                    "- Decision reason: This appears to update the deployment target.",
                    "- Sources:",
                    "  - wiki/index.md",
                    "- Capture warnings:",
                    "  - Needs later human review.",
                    "- Duplicate candidates:",
                    "  - wiki/decisions/alpha.md: related lexical match",
                    "- Contradiction candidates:",
                    "  - wiki/decisions/alpha.md: draft says `Alpha deployment target is staging`; canonical says `Alpha deployment target is production`",
                    "",
                    "Capture draft:",
                    "Alpha deployment target is staging.",
                ]
            ),
        )

    def test_server_boundary_exposes_memory_capture_constants_after_extraction(self):
        from second_brain_mcp import memory_capture
        from second_brain_mcp.server import CLAIM_RE, CONFIDENCE_LEVELS, PAGE_TYPES

        self.assertIs(CLAIM_RE, memory_capture.CLAIM_RE)
        self.assertIs(PAGE_TYPES, memory_capture.PAGE_TYPES)
        self.assertIs(CONFIDENCE_LEVELS, memory_capture.CONFIDENCE_LEVELS)
