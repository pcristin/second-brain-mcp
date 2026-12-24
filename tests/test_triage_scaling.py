from pathlib import Path
from unittest.mock import patch
from triage_test_support import GitVaultTestCase
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.triage_save_events import reconcile_saved_inputs

class ScalingTests(GitVaultTestCase):
    def test_excluded_pages_do_not_rebuild_requests_on_every_sweep(self):
        from second_brain_mcp import triage_evidence
        object.__setattr__(self.vault, 'triage_config', TriageConfig(enabled=True))
        self.write('wiki/one.md', '---\nprivacy: private\n---\nExcluded note.')
        self.git('add', 'wiki')
        self.git('commit', '-qm', 'excluded page')
        with patch.object(triage_evidence, 'split_passages', wraps=triage_evidence.split_passages) as split:
            for _ in range(2):
                self.assertEqual(reconcile_saved_inputs(self.vault)['activated'], 0)
            split.assert_not_called()

    def test_known_jobs_use_one_snapshot_without_rebuilding_requests_or_writing_jobs(self):
        from second_brain_mcp import triage_evidence, triage_save_events, triage_snapshot
        from second_brain_mcp.triage_store import TriageStore
        object.__setattr__(self.vault, 'triage_config', TriageConfig(enabled=True))
        for i in range(30):
            self.write(f'wiki/note-{i:02}.md', f'---\ntitle: Note {i}\nscope: garden\n---\nFixture {i}.')
        self.git('add', 'wiki')
        self.git('commit', '-qm', 'fixture corpus')
        with patch.object(triage_snapshot, 'wiki_metadata', wraps=triage_snapshot.wiki_metadata) as snapshot, \
                patch.object(triage_evidence, 'split_passages', wraps=triage_evidence.split_passages) as split:
            first = reconcile_saved_inputs(self.vault, limit=25)
        self.assertEqual(first['activated'], 25)
        self.assertEqual(snapshot.call_count, 1)
        split.assert_not_called()
        with patch.object(triage_snapshot, 'wiki_metadata', wraps=triage_snapshot.wiki_metadata) as snapshot, \
                patch.object(triage_evidence, 'split_passages', wraps=triage_evidence.split_passages) as split, \
                patch.object(triage_save_events, 'git_bytes', wraps=triage_save_events.git_bytes) as git, \
                patch.object(TriageStore, 'prepare') as prepare:
            result = reconcile_saved_inputs(self.vault, limit=25)
        self.assertEqual(result, {**first, 'activated': 0})
        self.assertEqual(snapshot.call_count, 1)
        self.assertEqual(git.call_count, 26)  # HEAD and one source proof per page.
        split.assert_not_called()
        prepare.assert_not_called()
        final = reconcile_saved_inputs(self.vault, cursor=result['next_cursor'], limit=25)
        self.assertEqual(final, {'examined': 5, 'activated': 5, 'next_cursor': ''})

    def test_new_pointer_between_lookup_and_preparation_is_never_followed(self):
        object.__setattr__(self.vault, 'triage_config', TriageConfig(enabled=True))
        page = self.write('wiki/test.md', 'Original.')
        raw = self.write('raw/sources/new.md', 'Uncommitted target.')
        self.git('add', 'wiki')
        self.git('commit', '-qm', 'original')
        read = Path.read_bytes
        reads = []

        def change_pointer(path):
            reads.append(path)
            if path == page and reads.count(page) == 2:
                page.write_text('---\nsource_ref: raw/sources/new.md\n---\nChanged.')
            return read(path)

        with patch.object(Path, 'read_bytes', change_pointer):
            self.assertEqual(reconcile_saved_inputs(self.vault)['activated'], 0)
        self.assertNotIn(raw, reads)

    def test_invalid_catalog_does_not_stop_reconciliation(self):
        object.__setattr__(self.vault, 'triage_config', TriageConfig(enabled=True))
        self.write('wiki/one.md', 'Evidence.')
        self.git('add', 'wiki')
        self.git('commit', '-qm', 'note')
        with patch('second_brain_mcp.triage_save_events.load_project_catalog', side_effect=ValueError):
            self.assertEqual(reconcile_saved_inputs(self.vault)['activated'], 0)
        self.assertEqual(reconcile_saved_inputs(self.vault)['activated'], 1)

    def test_known_source_is_requeued_after_candidate_or_policy_input_changes(self):
        from dataclasses import replace
        from second_brain_mcp.triage_store import TriageStore
        config = TriageConfig(enabled=True)
        object.__setattr__(self.vault, 'triage_config', config)
        note = '---\ntitle: Crop\nscope: garden\n---\n'
        self.write('wiki/a.md', note + 'Plot 1.')
        candidate = self.write('wiki/b.md', note + 'Plot 2.')
        self.git('add', 'wiki')
        self.git('commit', '-qm', 'initial notes')
        self.assertEqual(reconcile_saved_inputs(self.vault, limit=1)['activated'], 1)
        self.assertEqual(reconcile_saved_inputs(self.vault, limit=1)['activated'], 0)
        candidate.write_text(note + 'Plot 3.')
        self.git('commit', '-qam', 'new candidate evidence')
        self.assertEqual(reconcile_saved_inputs(self.vault, limit=1)['activated'], 1)
        object.__setattr__(self.vault, 'triage_config', replace(config, model='jev-1.14.0'))
        self.assertEqual(reconcile_saved_inputs(self.vault, limit=1)['activated'], 1)
        store = TriageStore(self.root)
        self.assertEqual(len(store.jobs('invalidated', path='wiki/a.md')), 2)
        current, = store.jobs('ready', path='wiki/a.md')
        self.assertEqual(current['model'], 'jev-1.14.0')
        self.assertEqual(current['candidate_hashes'], {'wiki/b.md': self.hash('wiki/b.md')})

    def test_empty_queue_stops_after_one_lane_and_one_global_check(self):
        from second_brain_mcp.triage_store import TriageStore
        from second_brain_mcp.triage_worker import TriageWorker
        config = TriageConfig(enabled=True)
        object.__setattr__(self.vault, 'triage_config', config)
        store = TriageStore(self.root)
        worker = TriageWorker(self.vault, store, None, config)
        with patch.object(store, 'lease', wraps=store.lease) as lease:
            self.assertEqual(worker._admit_jobs(4), [])
            self.assertEqual(lease.call_count, 2)
        self.vault.save_memory('New evidence', 'A new choice.', page_type='decision')
        self.assertEqual(len(worker._admit_jobs(4)), 1)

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
