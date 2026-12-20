"""Standalone capture services retain persistence, trust and routing contracts."""
from dataclasses import replace
from unittest.mock import patch
from capture_review_service_support import CaptureReviewServicesCase


class CaptureServicesTests(CaptureReviewServicesCase):
    def test_save_duplicate_and_deferred_save_preserve_staging_and_provenance(self):
        self.write('unrelated', 'draft'); self.git('add', 'unrelated')
        args = dict(title='Route', content='Use cobalt.', page_type='decision', scope='atlas')
        saved = self.save.save_memory(**args)
        head = self.git('rev-parse', 'HEAD')
        self.assertTrue(saved['commit']['committed'])
        self.assertEqual(saved['classification']['status'], 'queued')
        self.assertIn('scope: atlas', (self.root / saved['path']).read_text())
        again = self.save.save_memory(**args)
        self.assertEqual(again['duplicate_of'], saved['path'])
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        deferred = self.save.save_memory(title='Later', content='Deferred fact.', _defer_commit=True)
        self.assertEqual(deferred['commit'], {})
        self.assertIn(deferred['path'], deferred['_changed_paths'])
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'unrelated')
        self.assertEqual(len(self.refreshes), 1)

    def test_canonical_save_failure_restores_pages_indexes_and_log(self):
        before = self.contents()
        with patch('second_brain_mcp.memory_operations.commit_exact_paths', side_effect=OSError('failed')):
            with self.assertRaisesRegex(ValueError, 'capture transaction failed'):
                self.save.save_memory(title='Interrupted', content='Durable fact.')
        self.assertEqual(self.contents(), before)
        self.assertEqual(self.refreshes, [])
        self.assertTrue(self.save.save_memory(title='Interrupted', content='Durable fact.')['commit']['committed'])

    def test_ingestion_preserves_external_evidence_and_sensitive_routing(self):
        result = self.ingest.ingest_source('External', 'Service uses cobalt.', source_uri='https://example.invalid/source')
        raw = (self.root / result['raw_path']).read_text()
        summary = (self.root / result['summary_path']).read_text()
        self.assertIn('Service uses cobalt.', raw)
        self.assertIn('trust_zone: external', summary)
        self.assertIn('review_required: true', summary)
        self.assertEqual(result['classification']['status'], 'queued')
        self.assertFalse(result['novelty_guidance']['automatic'])
        self.assertEqual(result['review']['status'], 'unresolved')
        private = self.ingest.ingest_source('Private note', 'A personal fact.', privacy='sensitive')
        self.assertTrue(private['raw_path'].startswith('raw/inbox/'))
        self.assertNotIn('novelty_guidance', private)
        self.assertNotIn('connection_guidance', private)

    def test_ingestion_commit_failure_restores_artifacts(self):
        before = self.contents()
        service = type(self.ingest)(replace(self.ingest.context, commit=lambda paths, msg: {'committed': False}))
        with self.assertRaisesRegex(RuntimeError, 'ingestion commit failed'):
            service.ingest_source('Rollback', 'External evidence.')
        self.assertEqual(self.contents(), before)
        self.assertEqual(self.refreshes, [])

    def test_explicit_review_preserves_durable_original_provenance(self):
        result=self.capture.capture_memory('Route proposal.',purpose='request_review',scope='atlas',speaker='Synthetic owner',source_uris=['https://example.invalid/note'])
        self.assertEqual(result['action'],'review')
        self.assertTrue(result['requested_action']['commit']['committed'])
        self.assertEqual(len(self.reader.list_reviews()['items']),1)
        raw=(self.root/result['path']).read_text()
        self.assertIn('atlas',raw);self.assertIn('https://example.invalid/note',raw)
        self.assertIn(result['path'],(self.root/'reviews/inbox.md').read_text())

    def test_recording_preserves_original_without_draft_retry(self):
        class Forbidden:
            def draft_memory(self,*args,**kwargs):raise AssertionError('drafting forbidden')
        self.provider=Forbidden()
        result=self.capture.capture_memory('Remember the cobalt route.',scope='atlas',purpose='record')
        self.assertEqual(result['action'],'recorded')
        self.assertIn('Remember the cobalt route.',(self.root/result['path']).read_text())
        self.assertIn('scope: atlas',(self.root/result['path']).read_text())
        self.assertFalse((self.root/'reviews/inbox.md').exists())

    def test_disabled_writes_fail_before_provider_or_file_changes(self):
        self.write_enabled = False
        before = self.contents()
        for call in (
            lambda: self.save.save_memory('Denied', 'Some text.'),
            lambda: self.ingest.ingest_source('Denied', 'Some text.'),
            lambda: self.capture.capture_memory('Some text.', purpose='record'),
            lambda: self.review.append_review('Denied', 'Some text.'),
        ):
            with self.assertRaisesRegex(ValueError, 'write tools are disabled'): call()
        self.assertEqual(self.contents(), before)
