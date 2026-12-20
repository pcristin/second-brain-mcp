from pathlib import Path
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_save_events import reconcile_saved_inputs

class ScalingTests(GitVaultTestCase):
    def test_unchanged_reconciliation_reuses_versioned_metadata(self):
        object.__setattr__(self.vault,'triage_config',TriageConfig(enabled=True))
        for i in range(300):self.write('wiki/note'+str(i)+'.md','---\ntitle: Note '+str(i)+'\ntype: decision\nprivacy: personal\n---\nFixture evidence.\n')
        self.git('add','wiki');self.git('commit','-qm','fixture corpus')
        reconcile_saved_inputs(self.vault,limit=25)
        original=Path.read_bytes;reads=[]
        def record(path):
            if path.is_relative_to(self.root/'wiki'):reads.append(path)
            return original(path)
        with patch.object(Path,'read_bytes',record):result=reconcile_saved_inputs(self.vault,limit=25)
        self.assertEqual(result['activated'],0)
        self.assertLessEqual(len(reads),100)

    def test_fresh_provider_dispatch_precedes_backlog_enumeration(self):
        from second_brain_mcp.triage_store import TriageStore
        from second_brain_mcp.triage_worker import TriageWorker
        from test_triage_policy import ChoiceFixture
        object.__setattr__(self.vault,'triage_config',TriageConfig(enabled=True))
        self.vault.save_memory('Fresh','A new decision.',page_type='decision')
        enumeration=[]
        class Provider(ChoiceFixture):
            def evaluate(inner,state,questions):
                self.assertEqual(enumeration,[])
                return super().evaluate(state,questions)
        def enumerate(*args,**kwargs):enumeration.append(True);return {'next_cursor':''}
        worker=TriageWorker(self.vault,TriageStore(self.root),Provider(),self.vault.triage_config)
        with patch('second_brain_mcp.triage_worker.seed_backlog',enumerate):worker.run_once()
