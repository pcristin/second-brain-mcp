"""Exercise the offline report through the CLI with private synthetic inputs."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from second_brain_mcp.metrics import METRICS_LOG_REL
from second_brain_mcp.provider_config import EmbeddingConfiguration
from second_brain_mcp.release_identity import diagnostic_release_id
from second_brain_mcp.vault import Vault
from second_brain_mcp.vault_support import RETRIEVAL_DB_REL


CLI = Path(__file__).resolve().parents[1] / "scripts" / "diagnose.py"
CANARY = "private-canary-Orchid"
# A caught exception must not hide an attempted write or connection.
GUARD = """
import os, pathlib, runpy, shutil, sys
root = pathlib.Path(sys.argv[1]).resolve().parents[1]
directories = os.get_exec_path() + os.defpath.split(os.pathsep)
git = shutil.which("git", path=os.pathsep.join(p for p in directories if os.path.isabs(p)))
def check(event, args):
    if event == 'open':
        if not args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            return
    elif event == 'subprocess.Popen' and args[0] == git:
        if args[1] == [git, '--no-optional-locks', '-c', 'core.fsmonitor=false',
                       '-c', 'core.hooksPath=' + os.devnull, '-C', str(root), 'ls-files', '-z']:
            return
    elif not event.startswith(('socket.', 'subprocess.', 'os.fork', 'os.exec', 'os.posix_spawn',
                               'os.spawn', 'os.startfile', 'os.mkdir', 'os.rename',
                               'os.remove', 'os.system', 'os.chmod', 'os.link', 'os.symlink')):
        return
    os._exit(77)
sys.addaudithook(check)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = home / CANARY
        self.env = {
            "HOME": str(home), "PATH": os.environ["PATH"],
            "SECOND_BRAIN_MCP_HTTP_TOKEN": CANARY,
            "SECOND_BRAIN_MCP_PUBLIC_URL": "https://" + CANARY + ".invalid",
            "SECOND_BRAIN_EMBEDDING_MODEL": CANARY,
            "OPENAI_API_KEY": CANARY,
        }
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.page = self.root / "wiki" / (CANARY + ".md")
        self.page.parent.mkdir(parents=True)
        self.page.write_text("# " + CANARY + "\n" + CANARY, encoding="utf-8")
        self.db = self.root / RETRIEVAL_DB_REL
        self.log = self.root / METRICS_LOG_REL

    def inventory(self):
        def identity(path):
            if path.is_symlink():
                return os.readlink(path)
            digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
            return path.stat().st_mtime_ns, digest
        return {p: identity(p) for p in self.root.rglob("*")}

    def invoke(self, *args, code=0, **env):
        before = self.inventory()
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", GUARD, CLI, *args],
            cwd=self.root.parent, capture_output=True, text=True,
            env={**self.env, **env}, timeout=15,
        )
        self.assertEqual(before, self.inventory())
        for output in (result.stdout, result.stderr):
            for secret in (CANARY, str(self.root.parent), "https://", "Traceback"):
                self.assertNotIn(secret, output)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.returncode, code)
        return result.stdout

    def report(self, transport="stdio", *extra, **kwargs):
        return json.loads(self.invoke("--vault", self.root, "--transport", transport,
                                      "--json", *extra, **kwargs))

    def index(self):
        Vault(self.root).rebuild_retrieval_index()

    def job(self, status, age=0, due=None, model=None):
        now = datetime.now(timezone.utc)
        lineage = EmbeddingConfiguration(configured_model=model).lineage()
        with sqlite3.connect(self.db) as db:
            db.execute("""
                INSERT INTO embedding_jobs
                (status, reason, job_limit, provider, space_id, model, dimensions,
                 pending_before, created_at, updated_at, error, failure_code, next_attempt_at)
                VALUES (?, ?, 10, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
            """, (status, CANARY, lineage.provider, lineage.space_id, lineage.model,
                  lineage.dimensions, now.isoformat(), (now - timedelta(seconds=age)).isoformat(),
                  CANARY, CANARY, (now + timedelta(seconds=due)).isoformat() if due else ""))

    def test_local_only_fresh_and_insufficient_samples_are_normal(self):
        self.index()
        self.log.write_text(json.dumps({"event": "tool_call", "tool": CANARY}) + "\n")
        result = self.report(SECOND_BRAIN_MCP_ENABLE_OPENAI="1", SECOND_BRAIN_MCP_ENABLE_WRITE="1")
        self.assertEqual(result["status"], "healthy")
        self.assertEqual(result["access"], "read_only")
        self.assertEqual(result["transport"], "stdio")
        self.assertEqual(result["index"], "fresh")
        self.assertEqual(result["counts"]["documents"], 1)
        self.assertIsNone(result["counts"]["pending_embeddings"])
        self.assertEqual(result["reasons"], ["provider_disabled", "slo_insufficient_data"])
        self.assertTrue(result["versions"]["server"])
        self.assertTrue(result["versions"]["python"])
        self.assertEqual(self.report("stdio", "--write")["access"], "read_write")
        text = self.invoke("--vault", self.root, "--transport", "stdio")
        self.assertIn("provider_disabled", text)
        self.assertIn("slo_insufficient_data", text)

    def test_missing_then_stale_index_without_creating_or_repairing_it(self):
        self.assertFalse(self.db.parent.exists())
        self.assertEqual(self.report()["index"], "missing")
        self.assertFalse(self.db.parent.exists())
        self.index()
        self.page.write_text("New " + CANARY)
        stale = self.report()
        self.assertEqual(stale["index"], "stale")
        self.assertEqual(stale["status"], "attention")
        self.assertIn("retrieval_stale", stale["reasons"])
        self.assertNotIn("vectors_pending", stale["reasons"])

    def test_active_progress_supersedes_historical_failure_only_for_the_same_space(self):
        self.index()
        self.job("failed")
        self.job("running", model="unrelated")
        enabled = {"SECOND_BRAIN_MCP_ENABLE_OPENAI": "1", "SECOND_BRAIN_MCP_ENABLE_WRITE": "1"}
        failed = self.report("http", **enabled)
        self.assertEqual(failed["status"], "attention")
        self.assertEqual(failed["access"], "read_write")
        self.assertIn("queue_failed", failed["reasons"])
        self.assertGreater(failed["counts"]["pending_embeddings"], 0)
        self.job("running")
        active = self.report("http", **enabled)
        self.assertEqual(active["status"], "recovering")
        self.assertIn("queue_progressing", active["reasons"])
        self.assertNotIn("queue_failed", active["reasons"])
        self.assertEqual(active["counts"]["running"], 1)
        self.assertIn("queue_progressing", self.invoke(
            "--vault", self.root, "--transport", "http", **enabled))

    def test_expired_work_and_bounded_retry(self):
        self.index()
        self.job("queued", age=3600)
        self.assertIn("queue_stalled", self.report("http", SECOND_BRAIN_MCP_ENABLE_OPENAI="1")["reasons"])
        self.job("retry_wait", due=300)
        self.assertIn("queue_progressing", self.report("http", SECOND_BRAIN_MCP_ENABLE_OPENAI="1")["reasons"])

    def test_superseded_jobs_preserve_index_counts_and_do_not_hide_a_current_failure(self):
        self.index()
        self.job("superseded")
        enabled = {"SECOND_BRAIN_MCP_ENABLE_OPENAI": "1"}
        result = self.report("http", **enabled)
        self.assertEqual(result["index"], "fresh")
        self.assertEqual(result["counts"]["documents"], 1)
        self.assertIn("vectors_pending", result["reasons"])
        self.job("failed")
        self.job("superseded")
        self.assertIn("queue_failed", self.report("http", **enabled)["reasons"])

    def test_long_metrics_journal_requires_coverage_and_skips_the_older_prefix(self):
        from second_brain_mcp.diagnostic_snapshot import slo_status
        self.index()
        now = datetime.now(timezone.utc)
        event = json.dumps({"ts": now.isoformat(), "event": "http_request"}) + "\n"
        older = json.dumps({"ts": (now - timedelta(days=2)).isoformat()}) + "\n"
        with patch("second_brain_mcp.diagnostic_snapshot.MAX_METRICS_BYTES", 512):
            self.log.write_text(CANARY + "\n" + event * 20)
            self.assertEqual(slo_status(self.root), "unknown")
            self.log.write_text(CANARY + "\n" + event * 20 + older + event)
            self.assertEqual(slo_status(self.root), "insufficient_data")
        with patch("second_brain_mcp.diagnostic_snapshot.MAX_METRICS_BYTES", len(older + event)):
            self.assertEqual(slo_status(self.root), "insufficient_data")

    def test_release_identity_matches_the_service_with_untracked_and_deleted_files(self):
        from second_brain_mcp import release_identity
        app = self.root.parent / "application"
        package = app / "second_brain_mcp"
        package.mkdir(parents=True)
        tracked = package / "tracked.py"
        tracked.write_text("VERSION = 1")
        subprocess.run(["git", "init", "-q"], cwd=app, check=True)
        subprocess.run(["git", "add", "second_brain_mcp"], cwd=app, check=True)
        (package / "untracked.py").write_text(CANARY)
        custom = self.root.parent / "custom-bin"
        custom.mkdir()
        (custom / "git").symlink_to(shutil.which("git"))
        with patch.object(release_identity, "__file__", str(package / "release_identity.py")):
            self.assertEqual(diagnostic_release_id(), release_identity.release_id(app))
            with patch.dict(os.environ, {"PATH": str(custom)}):
                self.assertEqual(diagnostic_release_id(), release_identity.release_id(app))
            # A launcher may expose no Git itself. Keep the default system
            # search path as a fallback, without searching the current directory.
            expected = release_identity.release_id(app)
            with patch.dict(os.environ, {"PATH": "."}), patch.object(os, "defpath", str(custom)):
                self.assertEqual(diagnostic_release_id(), expected)
            tracked.unlink()
            self.assertEqual(diagnostic_release_id(), release_identity.release_id(app))
            with patch.dict(os.environ, {"GIT_INDEX_FILE": str(self.root / "ignored")}):
                isolated = diagnostic_release_id()
            self.assertEqual(isolated, release_identity.release_id(app))

    def test_no_private_errors_from_broken_files_arguments_or_settings(self):
        bad = ("--vault", self.root, "--transport", CANARY)
        self.assertIn("invalid_arguments", self.invoke(*bad, code=2))
        self.assertIn("invalid_arguments", json.loads(self.invoke("--json", *bad, code=2))["reasons"])
        self.assertIn("vault_unavailable", json.loads(self.invoke(
            "--vault", self.root / CANARY, "--transport", "stdio", "--json", code=1))["reasons"])
        self.index()
        self.assertIn("provider_config_invalid", self.report(
            "http", SECOND_BRAIN_MCP_ENABLE_OPENAI="1", SECOND_BRAIN_EMBEDDING_DIMENSIONS=CANARY,
        )["reasons"])
        self.db.write_bytes(CANARY.encode())
        self.assertIn("index_unavailable", self.report()["reasons"])
        self.assertIn("index_unavailable", self.invoke("--vault", self.root, "--transport", "stdio"))

    def test_symlinks_and_sqlite_sidecars_never_claim_freshness(self):
        self.index()
        sidecar = Path(str(self.db) + "-wal")
        sidecar.write_bytes(CANARY.encode())
        self.assertIn("index_unavailable", self.report()["reasons"])
        sidecar.unlink()
        original = self.db.rename(self.root / "original")
        self.db.symlink_to(original)
        self.assertIn("index_unavailable", self.report()["reasons"])
        self.db.unlink()
        original.rename(self.db)
        (self.page.parent / "other.md").symlink_to(self.page)
        self.assertNotEqual(self.report()["index"], "fresh")

    def test_unreadable_and_malformed_metrics_never_override_a_known_failure(self):
        self.index()
        self.log.write_text(CANARY)
        broken = self.report()
        self.assertEqual(broken["status"], "unverified")
        self.assertIn("slo_status_unknown", broken["reasons"])
        self.job("failed")
        failed = self.report("http", SECOND_BRAIN_MCP_ENABLE_OPENAI="1")
        self.assertEqual(failed["status"], "attention")
        self.assertIn("queue_failed", failed["reasons"])
        self.log.unlink()
        self.log.symlink_to(self.page)
        self.assertIn("slo_status_unknown", self.report()["reasons"])

    def test_only_current_release_samples_can_fail_the_service_budget(self):
        self.index()
        record = {
            "event": "tool_call", "tool": "recall_context", "mode": "fast",
            "ts": datetime.now(timezone.utc).isoformat(), "duration_ms": 60000,
            "query": CANARY, "release_id": CANARY, "endpoint": CANARY,
        }
        self.log.write_text((json.dumps(record) + "\n") * 100)
        self.assertIn("slo_insufficient_data", self.report()["reasons"])
        record["release_id"] = diagnostic_release_id()
        self.log.write_text((json.dumps(record) + "\n") * 100)
        result = self.report()
        self.assertEqual(result["status"], "attention")
        self.assertIn("slo_failing", result["reasons"])

    def test_prior_failures_alone_do_not_block_a_fully_covered_index(self):
        self.index()
        self.job("failed")
        lineage = EmbeddingConfiguration().lineage()
        with sqlite3.connect(self.db) as db:
            db.execute("""
                INSERT INTO chunk_embeddings
                SELECT chunk_id, embedding_hash, ?, ?, ?, ?, ?, ? FROM chunks
            """, (lineage.provider, lineage.space_id, lineage.model, lineage.dimensions,
                  CANARY.encode(), datetime.now(timezone.utc).isoformat()))
        enabled = self.report("http", SECOND_BRAIN_MCP_ENABLE_OPENAI="1")
        self.assertEqual(enabled["counts"]["pending_embeddings"], 0)
        self.assertEqual(enabled["counts"]["failed"], 1)
        self.assertNotIn("queue_failed", enabled["reasons"])
        self.assertEqual(enabled["status"], "healthy")
        missing = self.report("http", SECOND_BRAIN_MCP_ENABLE_OPENAI="1", OPENAI_API_KEY="")
        self.assertIn("embedding_config_missing", missing["reasons"])

    def test_only_the_documented_keys_are_exported_in_json(self):
        self.index()
        result = self.report()
        self.assertEqual(set(result), {
            "schema_version", "versions", "transport", "access", "provider", "index",
            "counts", "reasons", "status", "next_steps",
        })
        self.assertEqual(set(result["counts"]), {
            "documents", "chunks", "pending_embeddings", "queued", "running", "retry_wait", "failed",
        })
        self.assertEqual(len(result["reasons"]), len(result["next_steps"]))
        self.assertEqual(set(result["versions"]), {"server", "mcp", "python", "sqlite"})
        from second_brain_mcp.diagnostics import report
        with patch("second_brain_mcp.diagnostics.version", return_value="1.0.0+" + CANARY):
            safe = report(self.root, transport="stdio")
        self.assertEqual(safe["versions"]["mcp"], "unknown")
        self.assertNotIn(CANARY, json.dumps(safe))
