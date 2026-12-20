from unittest.mock import patch
from dataclasses import replace
from triage_test_support import GitVaultTestCase
from second_brain_mcp.frontmatter import strip_frontmatter

PAGE='---\ntitle: Note\ntype: concept\nstatus: active\nprivacy: personal\ntrust_zone: canonical\n---\n'


class LegacyConsolidationTests(GitVaultTestCase):
    def seed(self):
        self.paths=['wiki/concepts/a.md','wiki/concepts/b.md']
        for path in self.paths:
            self.write(path,PAGE+'Context. '*400+'\nOnly after explicit approval.\n')
        self.git('add','.');self.git('commit','-qm','evidence')

    def test_preserves_tail_and_undo_restores_exact_sources(self):
        self.seed();before={p:(self.root/p).read_bytes() for p in self.paths}
        result=self.vault.consolidate_memories(self.paths,title='Combined')
        self.assertEqual((self.root/result['path']).read_text().count('Only after explicit approval.'),2)
        self.assertEqual(result['outcome'],'applied')
        undone=self.vault.undo_memory_operation(operation_id=result['operation_id'],undo_id='undo-combined',reason='test undo')
        self.assertEqual(undone['outcome'],'applied')
        self.assertEqual(before,{p:(self.root/p).read_bytes() for p in self.paths})

    def test_failed_jev_check_writes_nothing(self):
        self.seed();head=self.git('rev-parse','HEAD')
        self.vault=replace(self.vault,triage_config=replace(self.vault.triage_config,enabled=True))
        with patch.dict('os.environ',{'SECOND_BRAIN_JEV_WORKFLOW':'1'}), patch.object(type(self.vault),'verify_consolidation',return_value={'safe_to_apply':False}):
            result=self.vault.consolidate_memories(self.paths,title='Unsafe',content='Only context')
        self.assertEqual(result['outcome'],'conflict')
        self.assertEqual(self.git('rev-parse','HEAD'),head)
        self.assertFalse((self.root/result['path']).exists())
        self.assertNotIn('consolidated_into',self.vault.read_page(self.paths[0]))

    def test_source_change_during_provider_call_fails_closed(self):
        self.seed();original_hashes={p:self.hash(p) for p in self.paths}
        self.vault=replace(self.vault,triage_config=replace(self.vault.triage_config,enabled=True))
        def provider(**kwargs):
            self.write(self.paths[0],PAGE+'Changed after snapshot\n')
            return {'safe_to_apply':True,'sources':[{'path':p,'content_sha256':h} for p,h in original_hashes.items()]}
        with patch.dict('os.environ',{'SECOND_BRAIN_JEV_WORKFLOW':'1'}),patch.object(type(self.vault),'verify_consolidation',side_effect=provider):
            result=self.vault.consolidate_memories(self.paths,title='Racing')
        self.assertEqual(result['outcome'],'conflict')
        self.assertFalse((self.root/result['path']).exists())

    def test_successful_jev_consolidation_replays_without_another_provider_charge(self):
        from test_workflow_judgments import WorkflowClient
        self.seed();client=WorkflowClient()
        self.vault=replace(self.vault,typesafe_client=client,triage_config=replace(self.vault.triage_config,enabled=True))
        with patch.dict('os.environ',{'SECOND_BRAIN_JEV_WORKFLOW':'1'}):
            first=self.vault.consolidate_memories(self.paths,title='Verified')
            replay=self.vault.consolidate_memories(self.paths,title='Verified')
        self.assertEqual(first['outcome'],'applied')
        self.assertEqual(first['classification']['status'],'queued')
        self.assertEqual(replay['outcome'],'already_applied')
        self.assertEqual(len(client.calls),1)

    def test_partial_write_failure_restores_sources_and_leaves_no_target(self):
        self.seed();before={p:(self.root/p).read_bytes() for p in self.paths}
        head=self.git('rev-parse','HEAD')
        def fault(point):
            if point=='after_replace:'+self.paths[0]:raise RuntimeError('injected storage failure')
        with patch('second_brain_mcp.memory_operations._fault_point',side_effect=fault):
            result=self.vault.consolidate_memories(self.paths,title='Interrupted')
        self.assertEqual(result['outcome'],'conflict')
        self.assertEqual(result['conflicts'][0]['reason'],'operation_write_failed')
        self.assertEqual(self.git('rev-parse','HEAD'),head)
        self.assertEqual(before,{p:(self.root/p).read_bytes() for p in self.paths})
        self.assertEqual(list((self.root/'wiki/concepts').glob('consolidated-*.md')),[])

    def test_external_source_cannot_be_promoted_by_legacy_merge(self):
        self.seed()
        self.write(self.paths[0],PAGE.replace('trust_zone: canonical','trust_zone: external')+'Unverified claim')
        with self.assertRaisesRegex(ValueError,'canonical'):
            self.vault.consolidate_memories(self.paths,title='Promotion')

    def test_protected_target_types_cannot_be_created_as_unprotected(self):
        self.seed()
        for page_type in ('goal','person'):
            with self.subTest(page_type=page_type),self.assertRaisesRegex(ValueError,'protected'):
                self.vault.consolidate_memories(self.paths,title='Protected',page_type=page_type)

    def test_local_budget_failure_inside_guard_is_reported_in_domain_metrics(self):
        from second_brain_mcp.metrics import metrics_status
        from second_brain_mcp.tool_executor import ToolExecutor
        self.seed();self.vault=replace(self.vault,triage_config=replace(self.vault.triage_config,enabled=True))
        with patch.dict('os.environ',{'SECOND_BRAIN_JEV_WORKFLOW':'1'}),patch('second_brain_mcp.triage_store.TriageStore.reserve',return_value=False):
            result=ToolExecutor(self.vault).execute('consolidate_memories',{'source_paths':self.paths,'title':'Budget blocked'})
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content['outcome'],'conflict')
        summary=metrics_status(self.root)['jev']
        self.assertEqual(summary['by_reason'].get('local_budget_exhausted'),1)
        self.assertEqual(summary['by_decision'].get('withheld'),1)
