"""Recording attribution does not manufacture owner authority or review work."""
import json
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from second_brain_mcp.source_connections import parse_raw_source
from second_brain_mcp.vault import Vault
from second_brain_mcp.triage_store import TriageStore


class CaptureRoleRecordingTests(GitVaultTestCase):
    def test_ignored_originals_preserve_roles_and_restart_without_review_backlog(self):
        self.write('.gitignore', 'raw/\n.second-brain-state/\n')
        self.git('add', '.gitignore'); self.git('commit', '-qm', 'ignore originals')
        for role in ['assistant', 'tool', 'unknown', 'mixed', 'external', 'owner', 'guest']:
            with self.subTest(role=role):
                args = dict(content='An uncertain attributed observation.',purpose='record',speaker='Named source',speaker_role=role)
                first = self.vault.capture_memory(**args)
                self.assertEqual(first['outcome'], 'recorded_unverified')
                self.assertEqual(first['recording']['status'], 'complete')
                self.assertTrue(first['recording']['durable_receipt']['registered'])
                self.assertFalse(first['review_required'])
                self.assertFalse(first['verification']['facts_externally_verified'])
                raw = (self.root/first['path']).read_bytes()
                doc = parse_raw_source(first['path'],first['path'],raw)
                self.assertEqual(json.loads(doc.content)['caller_context']['speaker_role'], role)
                second = Vault(self.root,write_enabled=True).capture_memory(**args)
                self.assertEqual(first['capture_evidence']['content_sha256'], second['capture_evidence']['content_sha256'])
                self.assertTrue(second['recording']['durable_receipt']['replayed'])
        self.assertFalse((self.root/'reviews/inbox.md').exists())
        self.assertEqual(TriageStore(self.root).jobs(), [])

    def test_nonowner_registration_failure_retains_exact_original_for_retry(self):
        self.write('.gitignore', 'raw/\n.second-brain-state/\n')
        self.git('add','.gitignore');self.git('commit','-qm','ignore originals')
        args=dict(content='No authority is implied by this report.',purpose='record',speaker_role='assistant')
        with patch('second_brain_mcp.attributed_capture_store._schema',side_effect=OSError('private backend detail')):
            with self.assertRaises(OSError):self.vault.capture_memory(**args)
        originals=list((self.root/'raw/sources').glob('capture-*.md'))
        self.assertEqual(len(originals),1)
        before=originals[0].read_bytes()
        result=Vault(self.root,write_enabled=True).capture_memory(**args)
        self.assertEqual(result['recording']['status'],'complete')
        self.assertEqual(originals[0].read_bytes(),before)
        self.assertFalse((self.root/'reviews/inbox.md').exists())

    def test_mcp_registration_error_is_sanitized_and_reports_retained_original(self):
        from second_brain_mcp.tool_executor import ToolExecutor
        self.write('.gitignore','raw/\n.second-brain-state/\n')
        self.git('add','.gitignore');self.git('commit','-qm','ignore originals')
        args=dict(content='An uncertain assistant report.',purpose='record',speaker_role='assistant')
        with patch('second_brain_mcp.attributed_capture_store._schema',side_effect=OSError('PRIVATE FAILURE CONTENT')):
            result=ToolExecutor(self.vault).execute('capture_memory',args)
        self.assertTrue(result.is_error)
        failure=result.structured_content
        self.assertEqual(failure.get('error_code'),'capture_registration_failed')
        self.assertTrue(failure['retryable'])
        self.assertEqual(failure['recording']['status'],'retained_uncommitted')
        self.assertNotIn('PRIVATE FAILURE CONTENT',json.dumps(result.to_wire()))
        retry=ToolExecutor(Vault(self.root,write_enabled=True)).execute('capture_memory',args)
        self.assertFalse(retry.is_error)
        self.assertEqual(failure['capture_evidence']['path'],retry.structured_content['path'])

    def test_mcp_tampered_source_is_nonretryable_and_does_not_claim_retention(self):
        from second_brain_mcp.tool_executor import ToolExecutor
        args=dict(content='Original source.',purpose='record')
        first=self.vault.capture_memory(**args)
        target=self.root/first['path'];target.write_text('Changed bytes')
        failure=ToolExecutor(self.vault).execute('capture_memory',args)
        self.assertTrue(failure.is_error)
        self.assertEqual(failure.structured_content.get('error_code'),'capture_retention_failed')
        self.assertFalse(failure.structured_content['retryable'])
        self.assertNotIn('capture_evidence',failure.structured_content)
        self.assertEqual(target.read_text(),'Changed bytes')

    def test_registration_stage_source_loss_does_not_return_stale_retention_receipt(self):
        from second_brain_mcp.tool_executor import ToolExecutor
        from second_brain_mcp.attributed_capture_store import register_record
        def lose_original(root, evidence):
            (root/evidence['path']).unlink()
            return register_record(root,evidence)
        with patch('second_brain_mcp.attributed_capture_store.register_record',side_effect=lose_original):
            result=ToolExecutor(self.vault).execute('capture_memory',dict(content='Source can disappear.',purpose='record'))
        self.assertTrue(result.is_error)
        self.assertEqual(result.structured_content['recording']['status'],'unknown')
        self.assertNotIn('capture_evidence',result.structured_content)
