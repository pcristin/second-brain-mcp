import importlib.util
from datetime import datetime,timedelta,timezone
from unittest.mock import patch
from second_brain_mcp.vault import Vault
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_store import TriageStore
from triage_test_support import GitVaultTestCase

class Crash(BaseException):pass

class SaveEventTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.triage_save_events'),'save event integration missing')
        self.vault=Vault(self.root,write_enabled=True,triage_config=TriageConfig(enabled=True))
        self.store=TriageStore(self.root)

    def test_successful_save_queues_without_review_time_advance(self):
        with patch('second_brain_mcp.triage_save_events.wake_triage_worker') as wake:
            result=self.vault.save_memory('New decision','Use SQLite.',page_type='decision')
        self.assertTrue(result['commit']['committed'])
        self.assertEqual(result['classification']['status'],'queued')
        self.assertEqual(len(self.store.jobs(['ready'])),1)
        wake.assert_called_once_with(self.root)
        self.assertIsNone(self.store.get_state('schedule'))

    def test_deferred_save_waits_for_outer_commit(self):
        result=self.vault.save_memory('Deferred','Deferred text.',_defer_commit=True)
        self.assertEqual(self.store.jobs(['ready']),[])
        commit=self.vault._git_commit(result['_changed_paths'],'outer batch commit')
        self.assertTrue(commit['committed'])
        self.assertEqual(len(self.store.jobs(['ready'])),1)

    def test_commit_then_activation_crash_recovers(self):
        with patch('second_brain_mcp.triage_save_events.activate_saved_inputs',side_effect=Crash()):
            with self.assertRaises(Crash):self.vault.save_memory('Interrupted','A complete save.')
        self.assertEqual(len(self.store.jobs(['awaiting_commit'])),1)
        from second_brain_mcp.triage_save_events import reconcile_saved_inputs
        reconcile_saved_inputs(self.vault)
        jobs=self.store.jobs(['ready'])
        self.assertEqual(len(jobs),1)
        self.assertEqual(jobs[0]['byte_sha256'],self.hash(jobs[0]['path']))

    def test_queue_failure_keeps_successful_save_receipt(self):
        with patch('second_brain_mcp.triage_save_events.TriageStore',side_effect=OSError('disk unavailable')):
            result=self.vault.save_memory('Persisted','Keep this memory.')
        self.assertTrue(result['commit']['committed'])
        self.assertEqual(result['classification']['status'],'unavailable')
        self.assertTrue((self.root/result['path']).is_file())

    def test_rollback_duplicate_and_triage_edit_do_not_add_jobs(self):
        first=self.vault.save_memory('Existing','Original evidence.')
        second=self.vault.save_memory('Existing','Original evidence.')
        self.assertEqual(first['classification']['job_id'],second['classification']['job_id'])
        self.assertEqual(len(self.store.jobs(['ready'])),1)
        from second_brain_mcp.triage_save_events import stage_saved_inputs
        self.assertEqual(stage_saved_inputs(self.vault,[first['path']],baseline_rev=self.git('rev-parse','HEAD'),origin='triage'),[])
        with patch('second_brain_mcp.memory_operations.commit_exact_paths',side_effect=OSError('failed')):
            with self.assertRaises(ValueError):self.vault.save_memory('Failed','This is not committed.')
        self.assertEqual(len(self.store.jobs(['ready'])),1)

    def test_ingest_retained_archive_has_hashes_and_review_binding(self):
        result=self.vault.ingest_source('Archive','An archive of project evidence.',source_uri='https://example.invalid/archive')
        self.assertEqual(result['classification']['status'],'queued')
        jobs=[j for j in self.store.jobs(['ready']) if j['path']==result['summary_path']]
        self.assertEqual(len(jobs),1)
        self.assertEqual(jobs[0]['raw_path'],result['raw_path'])
        self.assertEqual(jobs[0]['review_id'],result['review']['review_id'])
        self.assertEqual(jobs[0]['source_hashes'][result['raw_path']],self.hash(result['raw_path']))

    def test_review_capture_and_promotion_queue_only_committed_versions(self):
        review=self.vault.append_review('Review me','A note requiring review.')
        self.assertEqual(review['classification']['status'],'queued')
        result=self.vault.promote_review_to_memory('Review me',page_type='decision',content='Reviewed decision.',review_id=review['review_id'])
        self.assertEqual(result['classification']['status'],'queued')
        self.assertTrue(any(j['path']==result['memory_path'] for j in self.store.jobs(['ready'])))

    def test_user_update_queues_operation_outputs(self):
        first=self.vault.save_memory('Old decision','Use SQLite.',page_type='decision',scope='atlas')
        result=self.vault.update_memory(operation_id='update-decision',previous_paths=[first['path']],expected_hashes={first['path']:self.hash(first['path'])},title='New decision',content='Use PostgreSQL.',reason='Owner changed the choice',scope='atlas',effective_at=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat())
        self.assertEqual(result['outcome'],'applied')
        self.assertEqual(result['classification']['status'],'queued')
        self.assertTrue(any(j['path']==result['path'] for j in self.store.jobs(['ready'])))

    def test_disabled_responses_are_unchanged(self):
        result=Vault(self.root,write_enabled=True,triage_config=TriageConfig()).save_memory('Disabled','Original save behavior.')
        self.assertNotIn('classification',result)

    def test_uncommitted_working_file_does_not_recover_as_ready(self):
        result=self.vault.save_memory('Uncommitted','Uncommitted.',_defer_commit=True)
        from second_brain_mcp.triage_save_events import stage_saved_inputs,reconcile_saved_inputs
        stage_saved_inputs(self.vault,[result['path']],baseline_rev=self.git('rev-parse','HEAD'))
        reconcile_saved_inputs(self.vault)
        self.assertEqual(self.store.jobs(['ready']),[])

    def test_ignored_retained_archive_uses_committed_summary_receipt(self):
        self.write('.gitignore','raw/sources/\n.second-brain-state/\n')
        self.git('add','.gitignore');self.git('commit','-qm','ignore archive bodies')
        result=self.vault.ingest_source('Ignored archive','Retained external evidence.',source_uri='https://example.invalid/source')
        self.assertTrue(result['commit']['committed'])
        self.assertEqual(result['classification']['status'],'queued')
        self.assertEqual(self.git('ls-files',result['raw_path']),'')

    def test_reconciliation_detects_ignored_archive_changes_at_same_head(self):
        from second_brain_mcp.triage_save_events import reconcile_saved_inputs
        self.write('.gitignore', 'raw/sources/\n.second-brain-state/\n')
        self.git('add', '.gitignore')
        self.git('commit', '-qm', 'ignore archive bodies')
        result = self.vault.ingest_source('Archive', 'Original external evidence.')
        self.assertEqual(reconcile_saved_inputs(self.vault)['activated'], 0)
        raw = self.root / result['raw_path']
        raw.write_bytes(raw.read_bytes().replace(b'Original', b'Changed'))
        self.assertEqual(reconcile_saved_inputs(self.vault)['activated'], 1)
        current, = self.store.jobs('ready', path=result['summary_path'])
        self.assertEqual(current['source_hashes'][result['raw_path']], self.hash(result['raw_path']))

    def test_matching_backlog_cannot_bypass_pending_intent_ancestry(self):
        from second_brain_mcp.triage_save_events import stage_saved_inputs, reconcile_saved_inputs
        self.write('wiki/one.md', 'Committed version.')
        self.git('add', 'wiki')
        self.git('commit', '-qm', 'fixture')
        stage_saved_inputs(self.vault, ['wiki/one.md'], baseline_rev='f' * 40)
        self.assertEqual(reconcile_saved_inputs(self.vault)['activated'], 0)
        self.assertEqual(len(self.store.jobs('awaiting_commit')), 1)

    def test_capture_records_original_without_generated_classification(self):
        vault=Vault(self.root,write_enabled=True,triage_config=TriageConfig(enabled=True))
        result=vault.capture_memory(content='Alpha project context.',intent='remember project',purpose='record')
        self.assertEqual(result['action'],'recorded')
        self.assertTrue(result['recording']['durable_receipt']['registered'])
        self.assertFalse(result['verification']['facts_externally_verified'])
        self.assertFalse(any(j['path'].startswith('wiki/') for j in self.store.jobs(['ready'])))

    def test_connector_projection_exposes_classification(self):
        result=self.vault.ingest_connector_event(connector='gmail',event_id='message-1',event_type='message.received',observed_at='2026-07-20T18:00:00Z',title='Connector message',content='Durable external evidence.',content_type='text/plain',source_uri='https://example.invalid/message-1',source_path='',privacy='personal',metadata={'thread_id':'thread-1'})
        self.assertEqual(result['outcome'],'accepted')
        self.assertEqual(result['classification']['status'],'queued')
        self.assertTrue(any(j['path']==result['summary_path'] for j in self.store.jobs(['ready'])))

    def test_ingested_source_binding_does_not_parse_summary_as_review_block(self):
        result=self.vault.ingest_source('Bound source','External evidence.')
        from second_brain_mcp.triage_evidence import build_triage_bundle
        bundle=build_triage_bundle(self.vault,result['summary_path'],review_id=result['review']['review_id'])
        self.assertEqual(bundle['raw_path'],result['raw_path'])
        self.assertEqual(bundle['metadata']['trust_zone'],'external')

    def test_reconciliation_reuses_source_job_and_repairs_missing_review_job(self):
        source=self.vault.ingest_source('Retained','External source material.')
        from second_brain_mcp.triage_save_events import reconcile_saved_inputs
        reconcile_saved_inputs(self.vault)
        self.assertEqual(sum(j['path']==source['summary_path'] for j in self.store.jobs()),1)
        with patch('second_brain_mcp.triage_save_events.TriageStore',side_effect=OSError('queue unavailable')):
            review=self.vault.append_review('Missed review','A durable review capture.')
        self.assertTrue(review['commit']['committed'])
        reconcile_saved_inputs(self.vault)
        self.assertTrue(any(j['path']=='reviews/inbox.md' and j['review_id']==review['review_id'] and j['state']=='ready' for j in self.store.jobs()))

    def test_changed_archive_body_invalidates_retention_receipt(self):
        result=self.vault.ingest_source('Immutable archive','Original external evidence.')
        raw_path=self.root/result['raw_path']
        raw_path.write_bytes(raw_path.read_bytes().replace(b'Original external evidence.',b'Changed external evidence.'))
        from second_brain_mcp.triage_evidence import build_triage_bundle
        bundle=build_triage_bundle(self.vault,result['summary_path'])
        self.assertIn('source_record_mismatch',bundle['reasons'])

    def test_owner_undo_queues_restored_versions(self):
        first=self.vault.save_memory('Before undo','Use SQLite.',page_type='decision',scope='atlas')
        updated=self.vault.update_memory(operation_id='update-for-undo',previous_paths=[first['path']],expected_hashes={first['path']:self.hash(first['path'])},title='After undo',content='Use PostgreSQL.',reason='Changed choice',scope='atlas',effective_at=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat())
        self.assertEqual(updated['outcome'],'applied')
        result=self.vault.undo_memory_operation(operation_id='update-for-undo',undo_id='owner-undo',reason='Owner reverted the change')
        self.assertEqual(result['outcome'],'applied')
        self.assertEqual(result['classification']['status'],'queued')

    def test_reconciliation_during_save_keeps_intent_activatable(self):
        from second_brain_mcp.triage_save_events import stage_saved_inputs,reconcile_saved_inputs,activate_saved_inputs
        result=self.vault.save_memory('Concurrent','Evidence.',_defer_commit=True)
        intents=stage_saved_inputs(self.vault,[result['path']],baseline_rev=self.git('rev-parse','HEAD'))
        reconcile_saved_inputs(self.vault)
        self.assertEqual(self.store.jobs()[0]['state'],'awaiting_commit')
        self.git('add',result['path']);self.git('commit','-qm','finished save')
        receipt=activate_saved_inputs(self.vault,intents,{'committed':True,'rev':self.git('rev-parse','HEAD')})
        self.assertEqual(receipt['status'],'queued')
        self.assertEqual(self.store.jobs()[0]['state'],'ready')
