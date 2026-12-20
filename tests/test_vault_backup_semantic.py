"""Focused regression tests: backup semantic."""

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class VaultBackupSemanticTests(VaultTestCase):
    def test_backup_preserves_connector_replay_evidence_only(self):
        import tarfile

        from scripts import backup_second_brain
        from second_brain_mcp.connector_events import (
            accepted_envelope,
            accepted_event_rel,
            atomic_write_json,
            connector_projection_paths,
            normalize_event,
        )

        _temp_dir, root = self.make_root()
        files = {
            (
                "raw/quarantine/connector-events/gmail/"
                "quarantine.json"
            ): '{"status":"quarantined"}\n',
            "raw/sources/unreferenced.md": "not connector evidence\n",
            "raw/inbox/unreferenced.md": "not connector evidence\n",
            "raw/private/excluded.txt": "must not enter backup\n",
        }
        for rel, content in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        referenced = {}
        received_at = "2026-07-20T19:00:00Z"
        for event_id, body, privacy in (
            ("message-1", "retained source body", "personal"),
            (
                "message-2",
                "sensitive retained body",
                "sensitive",
            ),
        ):
            event = normalize_event(
                {
                    "connector": "gmail",
                    "event_id": event_id,
                    "event_type": "message.received",
                    "observed_at": "2026-07-20T18:00:00Z",
                    "title": event_id,
                    "content": body,
                    "privacy": privacy,
                }
            )
            raw_path, summary_path = connector_projection_paths(
                event,
                received_at,
            )
            referenced[raw_path] = body + "\n"
            raw_target = root / raw_path
            raw_target.parent.mkdir(parents=True, exist_ok=True)
            raw_target.write_text(body + "\n", encoding="utf-8")
            atomic_write_json(
                root / accepted_event_rel(event),
                accepted_envelope(
                    event,
                    raw_path=raw_path,
                    summary_path=summary_path,
                    received_at=received_at,
                ),
            )

        archive = backup_second_brain.create_backup(
            root,
            root / "backups",
            service_unit=None,
        )

        with tarfile.open(archive, "r:gz") as tar:
            names = set(tar.getnames())
        for rel in referenced:
            self.assertIn(rel, names)
        self.assertIn(
            "raw/quarantine/connector-events/gmail/quarantine.json",
            names,
        )
        self.assertTrue(
            any(name.startswith("raw/events/gmail/") for name in names)
        )
        for rel in (
            "raw/sources/unreferenced.md",
            "raw/inbox/unreferenced.md",
            "raw/private/excluded.txt",
        ):
            self.assertNotIn(rel, names)

        restore_root = root / "restored-connector"
        backup_second_brain.restore_backup(archive, restore_root)
        for rel, content in referenced.items():
            self.assertEqual(
                (restore_root / rel).read_text(encoding="utf-8"),
                content,
            )
        for rel in (
            "raw/sources/unreferenced.md",
            "raw/inbox/unreferenced.md",
            "raw/private/excluded.txt",
        ):
            self.assertFalse((restore_root / rel).exists())

    def test_backup_archive_excludes_secret_values_and_restores_searchable_vault(self):
        import json
        import tarfile
        from scripts import backup_second_brain
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "projects" / "alpha.md").write_text(
            "# Alpha\nAlpha durable backup target.\n",
            encoding="utf-8",
        )
        (root / ".env.local").write_text(
            "OPENAI_API_KEY=sk-private-value\nSECOND_BRAIN_MCP_HTTP_TOKEN=private-token\n",
            encoding="utf-8",
        )
        service_unit = root / "second-brain-mcp.service"
        service_unit.write_text(
            (
                "[Service]\n"
                "ExecStart=/var/lib/second-brain/vault/.venv/bin/python "
                "-m second_brain_mcp.native_server\n"
            ),
            encoding="utf-8",
        )
        Vault(root).rebuild_retrieval_index()
        output_dir = root / "backups"

        archive = backup_second_brain.create_backup(root, output_dir, service_unit=service_unit)

        raw_archive = archive.read_bytes()
        self.assertNotIn(b"sk-private-value", raw_archive)
        self.assertNotIn(b"private-token", raw_archive)
        with tarfile.open(archive, "r:gz") as tar:
            names = set(tar.getnames())
            self.assertIn("manifest.json", names)
            self.assertIn("wiki/projects/alpha.md", names)
            self.assertIn(".second-brain-cache/retrieval.sqlite3", names)
            self.assertIn("config/second-brain-mcp.service", names)
            manifest = json.load(tar.extractfile("manifest.json"))
        self.assertEqual(
            manifest["env_keys"],
            ["OPENAI_API_KEY", "SECOND_BRAIN_MCP_HTTP_TOKEN"],
        )
        self.assertNotIn("sk-private-value", json.dumps(manifest))

        verification = backup_second_brain.verify_backup(archive, expect_query="Alpha durable backup target")
        self.assertTrue(verification["ok"])
        self.assertGreaterEqual(verification["documents"], 1)

        restore_root = root / "restored"
        restore_result = backup_second_brain.restore_backup(archive, restore_root)

        self.assertTrue(restore_result["ok"])
        restored_results = Vault(restore_root).search_wiki("Alpha durable backup target")
        self.assertEqual(restored_results[0]["path"], "wiki/projects/alpha.md")
        self.assertTrue((restore_root / ".second-brain-cache" / "retrieval.sqlite3").exists())

    def test_restore_backup_refuses_existing_target_without_force(self):
        from scripts import backup_second_brain

        _temp_dir, root = self.make_root()
        archive = backup_second_brain.create_backup(root, root / "backups")
        restore_root = root / "restored"
        restore_root.mkdir()

        with self.assertRaises(FileExistsError):
            backup_second_brain.restore_backup(archive, restore_root)

    def test_create_backup_prunes_old_archives_when_keep_is_set(self):
        from scripts import backup_second_brain

        _temp_dir, root = self.make_root()
        (root / "wiki").mkdir(exist_ok=True)
        (root / "wiki" / "alpha.md").write_text("# Alpha\nAlpha backup retention target.\n", encoding="utf-8")
        output_dir = root / "backups"
        output_dir.mkdir()
        old_archives = [
            output_dir / f"second-brain-backup-2026010{index}T000000Z.tar.gz"
            for index in range(1, 4)
        ]
        for offset, archive in enumerate(old_archives, start=1):
            archive.write_text("old", encoding="utf-8")
            os.utime(archive, (1000 + offset, 1000 + offset))

        archive = backup_second_brain.create_backup(root, output_dir, service_unit=None, keep=2)

        remaining = sorted(path.name for path in output_dir.glob("second-brain-backup-*.tar.gz"))
        self.assertEqual(len(remaining), 2)
        self.assertIn(archive.name, remaining)
        self.assertIn(old_archives[-1].name, remaining)
        self.assertNotIn(old_archives[0].name, remaining)

    def test_deploy_includes_scheduled_backup_systemd_units(self):
        root = Path(__file__).resolve().parents[1]
        service = (root / "deploy" / "second-brain-backup.service").read_text(encoding="utf-8")
        timer = (root / "deploy" / "second-brain-backup.timer").read_text(encoding="utf-8")

        self.assertIn("Type=oneshot", service)
        self.assertIn("Environment=SECOND_BRAIN_BACKUP_DIR=/var/lib/second-brain/vault/backups", service)
        self.assertIn(
            "ExecStart=/opt/second-brain/.venv/bin/python -B /opt/second-brain/scripts/backup_second_brain.py create --root /var/lib/second-brain/vault --output-dir /var/lib/second-brain/vault/backups --keep 1",
            service,
        )
        self.assertIn("ProtectSystem=strict", service)
        self.assertIn("ReadWritePaths=/var/lib/second-brain/vault/backups", service)
        self.assertIn("OnCalendar=*-*-* 01:00:00 UTC", timer)
        self.assertIn("Persistent=true", timer)
        self.assertIn("Unit=second-brain-backup.service", timer)

    def test_queued_embedding_failure_does_not_fail_write(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        old_mode = os.environ.get("SECOND_BRAIN_AUTO_EMBEDDINGS")
        os.environ["SECOND_BRAIN_AUTO_EMBEDDINGS"] = "openai"
        self.addCleanup(
            lambda: os.environ.__setitem__("SECOND_BRAIN_AUTO_EMBEDDINGS", old_mode)
            if old_mode is not None
            else os.environ.pop("SECOND_BRAIN_AUTO_EMBEDDINGS", None)
        )
        vault = Vault(root, write_enabled=True, openai_enabled=True, openai_client=FailingEmbeddingOpenAIClient())

        result = vault.save_memory(title="Auto Embedding Failure", content="Alpha durable note.")
        drain_result = vault.drain_embedding_queue(max_jobs=1)

        self.assertTrue((root / result["path"]).exists())
        self.assertTrue(result["embedding_refresh"]["ok"])
        self.assertTrue(result["embedding_refresh"]["queued"])
        self.assertEqual(drain_result["processed"], 1)
        self.assertEqual(drain_result["jobs"][0]["status"], "failed")
        self.assertIn("embedding refresh failed", drain_result["jobs"][0]["error"])
        self.assertNotIn("embedding service unavailable", drain_result["jobs"][0]["error"])

    def test_semantic_search_ranks_by_embedding_similarity(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        (root / "wiki" / "concepts" / "beta.md").write_text("# Beta\nBeta note.\n", encoding="utf-8")
        vault = Vault(root, openai_enabled=True, openai_client=FakeOpenAIClient())

        vault.reindex_embeddings()
        results = vault.semantic_search_wiki("alpha")

        self.assertEqual(results[0]["path"], "wiki/concepts/alpha.md")
        self.assertGreater(results[0]["score"], results[1]["score"])

    def test_semantic_search_demotes_log_pages_below_canonical_pages(self):
        from second_brain_mcp.server import Vault

        class ArtifactRankingOpenAIClient(FakeOpenAIClient):
            def embed_text(self, text, model, dimensions):
                self.embedding_calls.append((text, model, dimensions))
                lower = text.lower()
                if "memory operation status" in lower:
                    base = [1.0, 0.0, 0.0]
                elif "log artifact" in lower:
                    base = [1.0, 0.0, 0.0]
                elif "canonical project" in lower:
                    base = [0.9, 0.1, 0.0]
                else:
                    base = [0.0, 1.0, 0.0]
                return (base + [0.0] * dimensions)[:dimensions]

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "log.md").write_text(
            "---\ntitle: Log\ntype: log\nstatus: active\nprivacy: personal\n---\n\n"
            "# Log\n\nLog artifact memory operation status.\n",
            encoding="utf-8",
        )
        (root / "wiki" / "projects" / "canonical.md").write_text(
            "---\ntitle: Canonical Project\ntype: project\nstatus: active\nprivacy: personal\n---\n\n"
            "# Canonical Project\n\nCanonical project memory operation status.\n",
            encoding="utf-8",
        )
        vault = Vault(root, openai_enabled=True, openai_client=ArtifactRankingOpenAIClient())

        vault.reindex_embeddings()
        results = vault.semantic_search_wiki("memory operation status", limit=2)
        explicit_results = vault.semantic_search_wiki("latest log memory operation status", limit=2)

        self.assertEqual(results[0]["path"], "wiki/projects/canonical.md")
        self.assertIn("demoted_artifact", results[1]["rank_signals"])
        self.assertEqual(explicit_results[0]["path"], "wiki/log.md")

    def test_semantic_search_demotes_blocked_status_unless_query_requests_blocked(self):
        from second_brain_mcp.server import Vault

        class StatusRankingOpenAIClient(FakeOpenAIClient):
            def embed_text(self, text, model, dimensions):
                self.embedding_calls.append((text, model, dimensions))
                lower = text.lower()
                if "alpha deployment" in lower:
                    base = [1.0, 0.0, 0.0]
                else:
                    base = [0.0, 1.0, 0.0]
                return (base + [0.0] * dimensions)[:dimensions]

        _temp_dir, root = self.make_root()
        (root / "wiki" / "projects").mkdir(parents=True)
        (root / "wiki" / "projects" / "active.md").write_text(
            "---\ntitle: Active Alpha\ntype: project\nstatus: active\nprivacy: personal\n---\n\n"
            "# Active Alpha\n\nAlpha deployment status reference.\n",
            encoding="utf-8",
        )
        (root / "wiki" / "projects" / "blocked.md").write_text(
            "---\ntitle: Blocked Alpha\ntype: project\nstatus: blocked\nprivacy: personal\n---\n\n"
            "# Blocked Alpha\n\nAlpha deployment status reference.\n",
            encoding="utf-8",
        )
        vault = Vault(root, openai_enabled=True, openai_client=StatusRankingOpenAIClient())

        vault.reindex_embeddings()
        current_results = vault.semantic_search_wiki("alpha deployment status reference", limit=2)
        blocked_results = vault.semantic_search_wiki("why is alpha deployment blocked", limit=2)

        self.assertEqual(current_results[0]["path"], "wiki/projects/active.md")
        self.assertEqual(current_results[1]["path"], "wiki/projects/blocked.md")
        self.assertIn("status", current_results[1]["rank_signals"])
        self.assertEqual(blocked_results[0]["path"], "wiki/projects/blocked.md")
        self.assertIn("status", blocked_results[0]["rank_signals"])

    def test_semantic_search_prefers_exact_term_coverage_over_topical_drift(self):
        from second_brain_mcp.server import Vault

        class TopicalDriftOpenAIClient(FakeOpenAIClient):
            def embed_text(self, text, model, dimensions):
                self.embedding_calls.append((text, model, dimensions))
                lower = text.lower()
                if "\n" not in text:
                    base = [1.0, 0.0, 0.0]
                elif "broad related retrieval note" in lower:
                    base = [1.0, 0.0, 0.0]
                elif "canonical storage policy" in lower:
                    base = [0.85, 0.15, 0.0]
                else:
                    base = [0.0, 1.0, 0.0]
                return (base + [0.0] * dimensions)[:dimensions]

        _temp_dir, root = self.make_root()
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / "wiki" / "decisions" / "broad.md").write_text(
            "---\ntitle: Broad Related Retrieval Note\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Broad Related Retrieval Note\n\nSQLite retrieval search cache implementation note.\n",
            encoding="utf-8",
        )
        (root / "wiki" / "decisions" / "canonical.md").write_text(
            "---\ntitle: Canonical Storage Policy\ntype: decision\nstatus: active\nprivacy: personal\n---\n\n"
            "# Canonical Storage Policy\n\nSQLite file rather than JSON future vector search work build on SQLite cache path.\n",
            encoding="utf-8",
        )
        vault = Vault(root, openai_enabled=True, openai_client=TopicalDriftOpenAIClient())

        vault.reindex_embeddings()
        results = vault.semantic_search_wiki(
            "SQLite file rather than JSON future vector search work build on SQLite cache path",
            limit=2,
        )

        self.assertEqual(results[0]["path"], "wiki/decisions/canonical.md")
        self.assertIn("term_coverage", results[0]["rank_signals"])

    def test_semantic_search_applies_openai_reranker_when_available(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        (root / "wiki" / "concepts" / "beta.md").write_text("# Beta\nBeta note.\n", encoding="utf-8")
        client = RerankingOpenAIClient(
            {
                "wiki/concepts/alpha.md": 0.1,
                "wiki/concepts/beta.md": 1.0,
            }
        )
        vault = Vault(root, openai_enabled=True, openai_client=client)

        vault.reindex_embeddings()
        results = vault.semantic_search_wiki("alpha", limit=2)

        self.assertEqual(results[0]["path"], "wiki/concepts/beta.md")
        self.assertIn("reranker", results[0]["rank_signals"])
        self.assertEqual(client.rerank_calls[0][0], "alpha")
        self.assertEqual(len(client.rerank_calls[0][1]), 2)
        self.assertEqual(client.rerank_calls[0][2], "gpt-5.4-mini")

    def test_semantic_search_uses_configured_fallback_reranker_model(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        (root / "wiki" / "concepts" / "beta.md").write_text("# Beta\nBeta note.\n", encoding="utf-8")
        old_primary = os.environ.get("SECOND_BRAIN_RERANK_MODEL")
        old_fallback = os.environ.get("SECOND_BRAIN_RERANK_FALLBACK_MODEL")
        os.environ.pop("SECOND_BRAIN_RERANK_MODEL", None)
        os.environ.pop("SECOND_BRAIN_RERANK_FALLBACK_MODEL", None)
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("SECOND_BRAIN_RERANK_MODEL", old_primary)
                if old_primary is not None
                else os.environ.pop("SECOND_BRAIN_RERANK_MODEL", None)
            )
        )
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("SECOND_BRAIN_RERANK_FALLBACK_MODEL", old_fallback)
                if old_fallback is not None
                else os.environ.pop("SECOND_BRAIN_RERANK_FALLBACK_MODEL", None)
            )
        )
        client = FallbackRerankingOpenAIClient()
        vault = Vault(root, openai_enabled=True, openai_client=client)

        vault.reindex_embeddings()
        results = vault.semantic_search_wiki("alpha", limit=2)

        self.assertEqual(results[0]["path"], "wiki/concepts/beta.md")
        self.assertEqual(client.rerank_models, ["gpt-5.4-mini", "gpt-5.4-nano"])

    def test_semantic_search_falls_back_when_openai_reranker_is_malformed(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        (root / "wiki" / "concepts" / "beta.md").write_text("# Beta\nBeta note.\n", encoding="utf-8")
        vault = Vault(root, openai_enabled=True, openai_client=MalformedRerankingOpenAIClient())

        vault.reindex_embeddings()
        results = vault.semantic_search_wiki("alpha", limit=2)

        self.assertEqual(results[0]["path"], "wiki/concepts/alpha.md")
        self.assertNotIn("reranker", results[0]["rank_signals"])

    def test_semantic_search_recovers_when_openai_reranker_omits_candidates(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "concepts").mkdir(parents=True)
        (root / "wiki" / "concepts" / "alpha.md").write_text("# Alpha\nAlpha note.\n", encoding="utf-8")
        (root / "wiki" / "concepts" / "beta.md").write_text("# Beta\nBeta note.\n", encoding="utf-8")
        vault = Vault(root, openai_enabled=True, openai_client=IncompleteRerankingOpenAIClient())

        vault.reindex_embeddings()
        results = vault.semantic_search_wiki("alpha", limit=2)

        self.assertEqual(results[0]["path"], "wiki/concepts/alpha.md")
        self.assertIn("reranker", results[0]["rank_signals"])
        self.assertIn("reranker", results[1]["rank_signals"])
