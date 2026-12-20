"""Focused regression tests: recall ranking."""

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class VaultRecallRankingTests(VaultTestCase):
    def test_recall_context_uses_entities_to_prefer_policy_decision(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / "wiki" / "projects" / "telegram-timeout.md").write_text(
            "---\ntitle: Clover Telegram Photo Queue\ntype: project\nstatus: active\nprivacy: personal\n---\n\n"
            "# Clover Telegram Photo Queue\n\n"
            "Clover sends seedling photos via Telegram. Delayed Telegram uploads leave the oldest images in the queue.",
            encoding="utf-8",
        )
        (root / "wiki" / "decisions" / "openclaw-policy.md").write_text(
            "---\ntitle: Clover OpenClaw Gateway and SQLite Storage\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Clover OpenClaw Gateway and SQLite Storage\n\n"
            "In the demo gateway, Telegram writes are intentionally allowed without manual confirmation. "
            "Safety relies on channel allowlist validation, MCP tool filtering, Git commits, and audit records.",
            encoding="utf-8",
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        result = vault.recall_context("How are Telegram writes protected without confirmation?", limit=3)

        self.assertEqual(result["recommended_context"][0]["path"], "wiki/decisions/openclaw-policy.md")
        self.assertIn("entity", result["recommended_context"][0]["rank_signals"])
        self.assertIn("type", result["recommended_context"][0]["rank_signals"])

    def test_recall_context_prefers_stronger_entity_decision_over_broad_decisions(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / "wiki" / "decisions" / "openclaw-installed.md").write_text(
            "---\ntitle: Clover Telegram Relay Trial\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Clover Telegram Relay Trial\n\n"
            "Clover volunteers installed an OpenClaw relay to send Telegram notices for the spring fair.",
            encoding="utf-8",
        )
        (root / "wiki" / "decisions" / "openclaw-rich-messages.md").write_text(
            "---\ntitle: Clover Telegram Flower Cards\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Clover Telegram Flower Cards\n\n"
            "OpenClaw delivers Telegram messages with illustrations of flowers and their Latin names.",
            encoding="utf-8",
        )
        (root / "wiki" / "decisions" / "openclaw-policy.md").write_text(
            "---\ntitle: Clover OpenClaw Gateway and SQLite Storage\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Clover OpenClaw Gateway and SQLite Storage\n\n"
            "In the demo gateway, Telegram writes are intentionally allowed without manual confirmation. "
            "Safety relies on allowlist validation and audit records.",
            encoding="utf-8",
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        result = vault.recall_context("How are Telegram writes protected without confirmation?", limit=3)

        self.assertEqual(result["recommended_context"][0]["path"], "wiki/decisions/openclaw-policy.md")

    def test_recall_context_prefers_current_lifecycle_page_and_allows_historical_query(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / "wiki" / "decisions" / "legacy-gateway.md").write_text(
            "---\n"
            "title: Billing Gateway Legacy Endpoint\n"
            "type: decision\n"
            "status: active\n"
            "privacy: personal\n"
            "valid_until: 2026-01-01\n"
            "superseded_by: wiki/decisions/current-gateway.md\n"
            "---\n\n"
            "# Billing Gateway Legacy Endpoint\n\n"
            "Billing gateway endpoint guidance used v1. "
            "Billing gateway endpoint teams previously used v1. "
            "Billing gateway endpoint migrations kept v1 temporarily.",
            encoding="utf-8",
        )
        (root / "wiki" / "decisions" / "current-gateway.md").write_text(
            "---\n"
            "title: Billing Gateway Current Endpoint\n"
            "type: decision\n"
            "status: active\n"
            "privacy: personal\n"
            "valid_from: 2026-01-02\n"
            "supersedes: wiki/decisions/legacy-gateway.md\n"
            "---\n\n"
            "# Billing Gateway Current Endpoint\n\n"
            "Billing gateway endpoint guidance uses v2.",
            encoding="utf-8",
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        current = vault.recall_context("Which billing gateway endpoint is current?", limit=2)
        historical = vault.recall_context("What was the historical billing gateway endpoint?", limit=2)

        self.assertEqual(current["recommended_context"][0]["path"], "wiki/decisions/current-gateway.md")
        self.assertIn("lifecycle", current["recommended_context"][0]["rank_signals"])
        self.assertEqual(historical["recommended_context"][0]["path"], "wiki/decisions/legacy-gateway.md")
        self.assertIn("historical", historical["recommended_context"][0]["rank_signals"])

    def test_recall_context_finds_lifecycle_page_by_metadata_date(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / "wiki" / "decisions" / "legacy-gateway.md").write_text(
            "---\n"
            "title: Billing Gateway Legacy Endpoint\n"
            "type: decision\n"
            "status: active\n"
            "privacy: personal\n"
            "valid_until: 2026-01-01\n"
            "superseded_by: wiki/decisions/current-gateway.md\n"
            "---\n\n"
            "# Billing Gateway Legacy Endpoint\n\n"
            "Billing gateway endpoint guidance used v1.",
            encoding="utf-8",
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        result = vault.recall_context("What expired on 2026-01-01?", limit=1, include_recent=False)

        self.assertEqual(result["recommended_context"][0]["path"], "wiki/decisions/legacy-gateway.md")
        self.assertIn("historical", result["recommended_context"][0]["rank_signals"])

    def test_recall_context_treats_past_tense_as_historical_query(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / "wiki" / "decisions" / "legacy-gateway.md").write_text(
            "---\n"
            "title: Billing Gateway Legacy Endpoint\n"
            "type: decision\n"
            "status: active\n"
            "privacy: personal\n"
            "valid_until: 2026-01-01\n"
            "superseded_by: wiki/decisions/current-gateway.md\n"
            "---\n\n"
            "# Billing Gateway Legacy Endpoint\n\n"
            "Billing gateway endpoint guidance used v1.",
            encoding="utf-8",
        )
        (root / "wiki" / "decisions" / "current-gateway.md").write_text(
            "---\n"
            "title: Billing Gateway Current Endpoint\n"
            "type: decision\n"
            "status: active\n"
            "privacy: personal\n"
            "valid_from: 2026-01-02\n"
            "supersedes: wiki/decisions/legacy-gateway.md\n"
            "---\n\n"
            "# Billing Gateway Current Endpoint\n\n"
            "Billing gateway endpoint guidance uses v2. "
            "Billing gateway endpoint current routing uses v2. "
            "Billing gateway endpoint teams use v2 now.",
            encoding="utf-8",
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        result = vault.recall_context("What was the billing gateway endpoint?", limit=2, include_recent=False)

        self.assertEqual(result["recommended_context"][0]["path"], "wiki/decisions/legacy-gateway.md")
        self.assertIn("historical", result["recommended_context"][0]["rank_signals"])

    def test_temporal_recall_expands_a_successor_before_rank_and_honors_as_of(self):
        from unittest.mock import patch

        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "decisions").mkdir(parents=True)
        old_path = "wiki/decisions/legacy-gateway.md"
        new_path = "wiki/decisions/current-gateway.md"
        (root / old_path).write_text(
            "---\n"
            "title: Legacy Billing Gateway\n"
            "type: decision\n"
            "status: active\n"
            "privacy: personal\n"
            "scope: atlas\n"
            "valid_until: 2026-10-01\n"
            f"superseded_by: {new_path}\n"
            "---\n\n"
            "# Legacy Billing Gateway\n\n"
            "legacy billing endpoint used gateway shard amber.",
            encoding="utf-8",
        )
        (root / new_path).write_text(
            "---\n"
            "title: Current Billing Gateway\n"
            "type: decision\n"
            "status: active\n"
            "privacy: personal\n"
            "scope: atlas\n"
            "valid_from: 2026-10-01\n"
            f"supersedes: [{old_path}]\n"
            "---\n\n"
            "# Current Billing Gateway\n\n"
            "current gateway shard cobalt.",
            encoding="utf-8",
        )
        vault = Vault(root)
        matched_old = [{
            "path": old_path,
            "title": "Legacy Billing Gateway",
            "score": 1.0,
            "snippets": [{"text": "legacy billing endpoint used gateway shard amber."}],
        }]
        with patch.object(Vault, "search_wiki", return_value=matched_old):
            before = vault.recall_context(
                "legacy billing endpoint",
                limit=3,
                include_recent=False,
                include_semantic=False,
                include_derived_signals=False,
                refresh_index=False,
                scope="atlas",
                as_of="2026-09-30",
            )
            current = vault.recall_context(
                "legacy billing endpoint",
                limit=3,
                include_recent=False,
                include_semantic=False,
                include_derived_signals=False,
                refresh_index=False,
                scope="atlas",
                as_of="2026-10-01",
            )

        self.assertEqual(
            [item["path"] for item in before["recommended_context"]],
            [old_path],
        )
        self.assertEqual(
            [item["path"] for item in current["recommended_context"]],
            [new_path],
        )
        self.assertEqual(current["temporal_as_of"], "2026-10-01T00:00:00Z")

    def test_temporal_recall_surfaces_both_explicit_conflicting_claims(self):
        from unittest.mock import patch

        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "decisions").mkdir(parents=True)
        paths = ["wiki/decisions/left.md", "wiki/decisions/right.md"]
        for path, value in zip(paths, ("amber", "cobalt")):
            (root / path).write_text(
                "---\n"
                f"title: Billing Gateway {value}\n"
                "type: decision\n"
                "status: active\n"
                "privacy: personal\n"
                "scope: atlas\n"
                "---\n\n"
                f"# Billing Gateway {value}\n\n"
                "## Structured Claims\n"
                "```json\n"
                f'[{{"subject":"Billing gateway","relation":"uses","value":"{value}","scope":"atlas"}}]\n'
                "```\n",
                encoding="utf-8",
            )
        vault = Vault(root)
        matches = [
            {"path": path, "title": path.rsplit("/", 1)[-1], "score": 1.0, "snippets": []}
            for path in paths
        ]
        with patch.object(Vault, "search_wiki", return_value=matches):
            result = vault.recall_context(
                "Billing gateway current deployment",
                limit=3,
                include_recent=False,
                include_semantic=False,
                include_derived_signals=False,
                refresh_index=False,
                scope="atlas",
            )

        self.assertEqual(
            {item["path"] for item in result["recommended_context"]},
            set(paths),
        )
        self.assertEqual(len(result["conflicts"]), 1)
        self.assertEqual(
            {path for value in result["conflicts"][0]["values"] for path in value["paths"]},
            set(paths),
        )

    def test_recall_context_demotes_future_validity_page_for_current_query(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / "wiki" / "decisions" / "active-routing.md").write_text(
            "---\n"
            "title: Payroll Routing Active Policy\n"
            "type: decision\n"
            "status: active\n"
            "privacy: personal\n"
            "valid_from: 2026-01-01\n"
            "---\n\n"
            "# Payroll Routing Active Policy\n\n"
            "Payroll routing policy uses rail alpha.",
            encoding="utf-8",
        )
        (root / "wiki" / "decisions" / "future-routing.md").write_text(
            "---\n"
            "title: Payroll Routing Current Policy\n"
            "type: decision\n"
            "status: active\n"
            "privacy: personal\n"
            "valid_from: 2999-01-01\n"
            "---\n\n"
            "# Payroll Routing Future Policy\n\n"
            "Payroll routing policy will use rail beta. "
            "Payroll routing policy transition notes mention current planning. "
            "Payroll routing policy teams should not use beta yet.",
            encoding="utf-8",
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        result = vault.recall_context("Which payroll routing policy is current?", limit=2)

        self.assertEqual(result["recommended_context"][0]["path"], "wiki/decisions/active-routing.md")
        self.assertIn("lifecycle", result["recommended_context"][0]["rank_signals"])
        self.assertEqual(result["recommended_context"][1]["path"], "wiki/decisions/future-routing.md")
        self.assertIn("lifecycle", result["recommended_context"][1]["rank_signals"])

    def test_recall_context_prefers_ssh_stdio_cache_path_page(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / "wiki" / "decisions" / "openclaw.md").write_text(
            "---\ntitle: Clover OpenClaw Gateway and SQLite Storage\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Clover OpenClaw Gateway and SQLite Storage\n\n"
            "The Second Brain embedding cache uses SQLite rather than JSON embeddings.",
            encoding="utf-8",
        )
        (root / "wiki" / "decisions" / "demo-stdio-cache.md").write_text(
            "---\ntitle: Clover Field Terminal over SSH Stdio\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Clover Field Terminal over SSH Stdio\n\n"
            "The Clover field terminal uses this SSH stdio MCP cache path for embeddings: "
            "`/var/lib/second-brain/vault/.second-brain-cache/embeddings.sqlite3`.",
            encoding="utf-8",
        )
        (root / "wiki" / "decisions" / "entity-signals.md").write_text(
            "---\ntitle: Clover Search Terms for Field Reports\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Clover Search Terms for Field Reports\n\n"
            "The glossary links the embedding cache and SSH stdio to the Clover field reports.",
            encoding="utf-8",
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        result = vault.recall_context("What is the embedding cache path for the SSH stdio Second Brain MCP setup?", limit=3)

        self.assertEqual(result["recommended_context"][0]["path"], "wiki/decisions/demo-stdio-cache.md")

    def test_recall_context_prefers_decision_over_review_log_for_embedding_storage(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / "wiki" / "decisions" / "storage.md").write_text(
            "---\ntitle: Clover OpenClaw Gateway and SQLite Storage\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Clover OpenClaw Gateway and SQLite Storage\n\n"
            "The demo uses a SQLite file rather than JSON embeddings for its Second Brain embedding cache.",
            encoding="utf-8",
        )
        (root / "wiki" / "review.md").write_text(
            "---\ntitle: Second Brain Retrieval Index Review\ntype: log\nstatus: active\nprivacy: personal\n---\n\n"
            "# Second Brain Retrieval Index Review\n\n"
            "Second Brain review notes mention embeddings, embeddings, and more embeddings, "
            "Second Brain embeddings, Second Brain embeddings, and retrieval.sqlite3 risks, "
            "but do not describe where storage lives.",
            encoding="utf-8",
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        result = vault.recall_context("Where are Second Brain embeddings stored now?", limit=3)

        self.assertEqual(result["recommended_context"][0]["path"], "wiki/decisions/storage.md")

    def test_recall_context_prefers_canonical_storage_policy_over_meta_hardening_decision(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / "wiki" / "decisions" / "storage.md").write_text(
            "---\ntitle: Clover OpenClaw Gateway and SQLite Storage\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Clover OpenClaw Gateway and SQLite Storage\n\n"
            "The demo uses a SQLite file rather than JSON embeddings for its Second Brain embedding cache.",
            encoding="utf-8",
        )
        (root / "wiki" / "decisions" / "embedding-hash-upgrade.md").write_text(
            "---\ntitle: Clover Embedding Hash Upgrade Regression Repair\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Clover Embedding Hash Upgrade Regression Repair\n\n"
            "Second Brain embedding reindex hardening fixed SQLite vector index regressions. "
            "The retrieval.sqlite3 database stores chunk embeddings and prevents stale embedding hashes after title changes.",
            encoding="utf-8",
        )
        (root / "wiki" / "decisions" / "retrieval-index-freshness.md").write_text(
            "---\ntitle: Clover Plant Index Refresh\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Clover Plant Index Refresh\n\n"
            "The Clover retrieval index checks for new plant descriptions when Markdown changes.",
            encoding="utf-8",
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        result = vault.recall_context("Where are Second Brain embeddings stored now?", limit=3)

        self.assertEqual(result["recommended_context"][0]["path"], "wiki/decisions/storage.md")

    def test_recall_context_keeps_meta_decision_first_for_meta_query(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / "wiki" / "decisions" / "storage.md").write_text(
            "---\ntitle: Clover OpenClaw Gateway and SQLite Storage\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Clover OpenClaw Gateway and SQLite Storage\n\n"
            "The demo uses a SQLite file rather than JSON embeddings for its Second Brain embedding cache. "
            "Embedding hash upgrade regression fixed storage safety.",
            encoding="utf-8",
        )
        (root / "wiki" / "decisions" / "embedding-hash-upgrade.md").write_text(
            "---\ntitle: Clover Embedding Hash Upgrade Regression Repair\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Clover Embedding Hash Upgrade Regression Repair\n\n"
            "Second Brain embedding reindex hardening fixed SQLite vector index regressions. "
            "The retrieval.sqlite3 database stores chunk embeddings and prevents stale embedding hashes after title changes.",
            encoding="utf-8",
        )
        vault = Vault(root)
        vault.rebuild_retrieval_index()

        result = vault.recall_context("How was the embedding hash upgrade regression fixed?", limit=2)

        self.assertEqual(result["recommended_context"][0]["path"], "wiki/decisions/embedding-hash-upgrade.md")
