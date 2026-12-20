"""Selective fast snapshots share capture intent across Vault instances."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from unittest.mock import patch

from second_brain_mcp.capture_write_intent import another_capture_preparing, capture_preparation
from second_brain_mcp.vault import Vault
from second_brain_mcp.vault_recall import RecallService
from triage_test_support import GitVaultTestCase


class CaptureAdmissionTests(GitVaultTestCase):
    def test_only_foreign_fast_reads_pin_and_release_the_first_attempt(self):
        reader = Vault(self.root, openai_enabled=False)
        entered, release = Event(), Event()

        def prepare():
            with capture_preparation(self.root, True):
                entered.set()
                self.assertTrue(release.wait(5))

        observed = []
        def attempt(*args):
            observed.append(bool(getattr(reader._mutation_local, 'wiki_source_read_depth', 0)))
            return {'stage_timings_ms': {}, 'degraded_reasons': []}, False

        with ThreadPoolExecutor(1) as pool, patch.object(RecallService, '_read_once', side_effect=attempt):
            task = pool.submit(prepare)
            try:
                self.assertTrue(entered.wait(5))
                reader.recall_context('marker', mode='fast')
                reader.recall_context('marker', mode='balanced')
                self.assertFalse(another_capture_preparing(self.root / 'other'))
                with capture_preparation(self.root, True):
                    reader.recall_context('marker')
            finally:
                release.set()
            task.result(timeout=5)
            reader.recall_context('marker')
        self.assertEqual(observed, [True, False, False, False])
        self.assertEqual(getattr(reader._mutation_local, 'wiki_source_read_depth', 0), 0)

    def test_a_queued_real_save_closes_admission_even_if_another_writer_prepares(self):
        preparing, publish, at_lock, unlock = (Event() for _ in range(4))
        other_started, other_done = Event(), Event()
        def warm(_):
            preparing.set()
            self.assertTrue(publish.wait(5))

        canonical = self.vault._canonical_mutation_lock
        @contextmanager
        def entering_exclusive(_vault):
            at_lock.set()
            self.assertTrue(unlock.wait(5))
            with canonical():
                yield

        def other_writer():
            with capture_preparation(self.root, True):
                other_started.set()
                self.assertTrue(other_done.wait(5))

        with ThreadPoolExecutor(2) as pool, patch(
                'second_brain_mcp.vault_capture_adapter._warm_save_catalog', warm), patch.object(
                    Vault, '_canonical_mutation_lock', entering_exclusive):
            pending = pool.submit(self.vault.save_memory, 'Writer admission', 'Fixture content')
            second = pool.submit(other_writer)
            try:
                self.assertTrue(preparing.wait(5))
                self.assertTrue(other_started.wait(5))
                self.assertTrue(another_capture_preparing(self.root))
                publish.set()
                self.assertTrue(at_lock.wait(5))
                self.assertFalse(another_capture_preparing(self.root))
                unlock.set()
                self.assertTrue(pending.result(timeout=5)['commit']['committed'])
                self.assertTrue(another_capture_preparing(self.root))
            finally:
                other_done.set()
                publish.set()
                unlock.set()
            second.result(timeout=5)
        self.assertFalse(another_capture_preparing(self.root))
