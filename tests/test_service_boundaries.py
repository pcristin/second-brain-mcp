"""Services can run independently of the Vault mixin composition."""
from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest

from second_brain_mcp.mutation_coordinator import MutationCoordinator
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.vault_triage import TriageReadService


class ServiceBoundaryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.locks = MutationCoordinator(self.root)

    def test_nested_mutations_advance_generation_once_and_release_after_failure(self):
        with self.assertRaisesRegex(ValueError, "abort"):
            with self.locks.canonical_mutation():
                with self.locks.canonical_mutation():
                    with self.locks.read_snapshot() as generation:
                        self.assertEqual(generation, 1)
                        self.assertTrue((self.root / ".second-brain-cache/vault.lock").exists())
                    raise ValueError("abort")
        with self.locks.canonical_mutation():
            self.assertEqual(self.locks.read_generation(), 2)
        self.assertEqual(self.locks.local.canonical_depth, 0)
        self.assertEqual(self.locks.local.depth, 0)

    def test_snapshot_rejects_canonical_mutation_and_leaves_generation_unchanged(self):
        with self.locks.read_snapshot() as generation:
            with self.locks.read_snapshot() as nested:
                self.assertEqual(nested, generation)
            with self.assertRaisesRegex(RuntimeError, "read snapshot"):
                with self.locks.canonical_mutation():
                    self.fail("mutation admitted")
        self.assertEqual(self.locks.read_generation(), 0)

    def test_index_guard_acquires_memo_before_thread_lock_and_releases_both(self):
        events = []
        @contextmanager
        def lock(name):
            events.append("enter " + name)
            try:
                yield
            finally:
                events.append("exit " + name)
        self.locks.thread_lock = lock("mutation")
        with self.locks.read_index(lock("memo")):
            events.append("read")
        self.assertEqual(events, ["enter memo", "enter mutation", "read", "exit mutation", "exit memo"])

    def test_triage_reads_need_only_root_and_config_and_do_not_initialize_storage(self):
        service = TriageReadService(self.root, TriageConfig(enabled=False))
        self.assertEqual(service.preview_triage()["proposals"], [])
        self.assertFalse(service.triage_status()["enabled"])
        self.assertFalse((self.root / ".second-brain-cache").exists())

    def test_verification_works_without_vault_and_detects_generation_change(self):
        from second_brain_mcp.verification_context import VerificationContext
        from second_brain_mcp.read_verification import snapshot, unchanged
        path = self.root / 'wiki/state.md'
        path.parent.mkdir()
        path.write_text('---\nprivacy: personal\n---\nThe release is installed.\n')
        context = VerificationContext(self.root, TriageConfig(enabled=False), None,
                                      self.locks.read_snapshot)
        generation, documents, warnings = snapshot(context, ['wiki/state.md'])
        self.assertEqual(warnings, [])
        self.assertEqual(len(documents), 1)
        self.assertTrue(unchanged(context, generation, documents))
        with self.locks.canonical_mutation():
            pass
        self.assertFalse(unchanged(context, generation, documents))

    def test_verification_provider_and_cache_accept_only_explicit_context(self):
        import os
        from unittest.mock import patch
        from second_brain_mcp.verification_context import VerificationContext
        from second_brain_mcp.read_verification import verify
        from tests.test_read_verification import ChoiceClient
        path = self.root / 'wiki/state.md'
        path.parent.mkdir()
        path.write_text('---\nprivacy: personal\n---\nThe release is installed.\n')
        client = ChoiceClient()
        context = VerificationContext(self.root, TriageConfig(enabled=True), client,
                                      self.locks.read_snapshot)
        with patch.dict(os.environ, {'SECOND_BRAIN_JEV_READ_VERIFICATION': '1'}):
            result = verify(context, query='Is the release installed?', evidence_paths=['wiki/state.md'])
            cached = verify(context, query='Is the release installed?', evidence_paths=['wiki/state.md'], allow_provider=False)
        self.assertEqual(result['status'], 'verified')
        self.assertTrue(cached['cache_hit'])
        self.assertEqual(len(client.calls), 1)

    def test_borrowed_transaction_restores_nesting_after_failure(self):
        self.locks.local.depth = 3
        with self.assertRaisesRegex(ValueError, 'abort'):
            with self.locks.borrow_canonical_transaction():
                with self.locks.read_snapshot() as generation:
                    self.assertEqual(generation, 0)
                raise ValueError('abort')
        self.assertEqual(self.locks.local.depth, 3)
        self.assertFalse(hasattr(self.locks.local, 'canonical_depth'))
