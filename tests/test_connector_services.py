"""Connector workflows with real Git, locks and projections, without Vault."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor


class ConnectorServiceTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.connector_event_service'),
                             'connector event service missing')
        from second_brain_mcp.connector_event_context import ConnectorEventContext, ConnectorReadContext
        from second_brain_mcp.connector_event_service import ConnectorEventService
        from second_brain_mcp.connector_event_reader import ConnectorEventReader
        from second_brain_mcp.connector_event_receipts import event_result, replay_result
        from second_brain_mcp.connector_projection_integrity import ConnectorProjectionContext
        from second_brain_mcp.source_projection import SourceProjectionContext
        from second_brain_mcp.memory_storage import MarkdownStorageService, MarkdownStorageContext, require_write
        from second_brain_mcp.memory_commit import MemoryCommitService, CommitContext, GitCommitService
        from second_brain_mcp.mutation_coordinator import MutationCoordinator
        from second_brain_mcp.triage_config import TriageConfig
        from second_brain_mcp import markdown, memory_paths, memory_validation
        from second_brain_mcp.frontmatter import yaml_scalar, strip_frontmatter
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git('init','-q','--initial-branch=main')
        self.git('config','user.name','Test'); self.git('config','user.email','test@example.invalid')
        self.write('.gitignore','raw/sources/**\nraw/inbox/**\n.second-brain-cache/**\n')
        self.write('wiki/index.md','# Wiki Index\n'); self.write('wiki/log.md','# Log\n')
        self.git('add','.'); self.git('commit','-qm','seed')
        locks = MutationCoordinator(self.root)
        storage = MarkdownStorageService(MarkdownStorageContext(self.root))
        self.writer = MemoryCommitService(CommitContext(self.root,TriageConfig(enabled=True),GitCommitService(self.root).commit))
        projection = SourceProjectionContext(self.root,memory_paths.slugify,memory_paths.available_path,
                                             yaml_scalar,markdown.extract_facts,storage.append_index_link)
        self.enabled = True; self.fail_commit = False; self.refreshes = []
        self.reader = ConnectorEventReader(ConnectorReadContext(self.root, lambda identity: self.reader.find_quarantine(identity)))
        self.service = ConnectorEventService(ConnectorEventContext(
            root=self.root, require_write=lambda: require_write(self.enabled), canonical_mutation=locks.canonical_mutation,
            clean_title=memory_validation.clean_title, projection=projection,
            integrity=ConnectorProjectionContext(self.root,strip_frontmatter,projection),
            append_log=storage.append_log, commit=self.commit, refresh_embeddings=self.refresh,
            event_result=event_result,replay_result=replay_result,
            quarantine=lambda *args: self.service.quarantine(*args), find_quarantine=self.reader.find_quarantine))

    def git(self,*args):
        return subprocess.check_output(['git',*args],cwd=self.root,stderr=subprocess.PIPE).decode().strip()

    def write(self,path,text):
        p=self.root/path; p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text);return p

    def commit(self,*args):
        return {'committed':False} if self.fail_commit else self.writer.commit(*args)

    def refresh(self):
        self.refreshes.append(self.git('rev-parse','HEAD'));return {'queued':True}

    def ingest(self,**kw):
        event=dict(connector='gmail',event_id='message-1',event_type='message.received',
                   observed_at='2026-07-20T18:00:00Z',title='Connector evidence',content='Durable external evidence.',
                   source_uri='https://example.invalid/message-1')
        return self.service.ingest_connector_event(**{**event,**kw})

    def snapshot(self):
        return {p.relative_to(self.root).as_posix():p.read_bytes()
                for folder in ('raw','wiki') for p in (self.root/folder).rglob('*') if p.is_file()}

    def test_accept_duplicate_and_conflict_preserve_classification_and_staging(self):
        self.write('unrelated.txt','keep staged'); self.git('add','unrelated.txt')
        accepted=self.ingest();head=self.git('rev-parse','HEAD')
        self.assertEqual(accepted['outcome'],'accepted')
        self.assertEqual(accepted['classification']['status'],'queued')
        self.assertIn('trust_zone: external',(self.root/accepted['summary_path']).read_text())
        self.assertNotIn(accepted['raw_path'],self.git('show','--pretty=','--name-only','HEAD'))
        self.assertEqual(self.ingest()['outcome'],'duplicate')
        self.assertEqual(self.git('rev-parse','HEAD'),head)
        self.assertEqual(len(self.refreshes),1)
        conflict=self.ingest(content='Changed event content.')
        self.assertEqual(conflict['quarantine_reason'],'event_id_payload_conflict')
        self.assertNotIn('Changed event content.',(self.root/conflict['event_path']).read_text())
        self.assertEqual(self.git('diff','--cached','--name-only'),'unrelated.txt')
        self.assertEqual(self.reader.status('gmail','message-1')['status'],'accepted')

    def test_sensitive_quarantine_is_body_free_and_idempotent(self):
        result=self.ingest(content='api_key=fixture-secret',metadata={'private':'fixture metadata'})
        self.assertEqual(result['outcome'],'quarantined')
        text=(self.root/result['event_path']).read_text()
        self.assertNotIn('fixture-secret',text);self.assertNotIn('fixture metadata',text)
        head=self.git('rev-parse','HEAD')
        self.ingest(content='api_key=fixture-secret',metadata={'private':'fixture metadata'})
        self.assertEqual(head,self.git('rev-parse','HEAD'));self.assertEqual(self.refreshes,[])
        status=self.reader.status('gmail','message-1')
        self.assertEqual(status['status'],'quarantined');self.assertNotIn('content',status)
        self.assertEqual(self.service.replay_connector_event('gmail','message-1')['reason'],'quarantined')

    def test_ingestion_and_quarantine_failed_commit_restore_files_then_retry(self):
        for content in ['Durable external evidence.','api_key=fixture-secret']:
            with self.subTest(content=content):
                before=self.snapshot(); head=self.git('rev-parse','HEAD');self.fail_commit=True
                with self.assertRaisesRegex(RuntimeError,'commit failed'):self.ingest(content=content)
                self.assertEqual(self.snapshot(),before);self.assertEqual(self.git('rev-parse','HEAD'),head)
                self.fail_commit=False
        self.assertEqual(self.ingest()['outcome'],'accepted');self.assertEqual(len(self.refreshes),1)

    def test_replay_repairs_only_summary_and_is_then_noop(self):
        accepted=self.ingest();raw=(self.root/accepted['raw_path']).read_bytes()
        self.write(accepted['summary_path'],'tampered summary with trust_zone: canonical')
        repaired=self.service.replay_connector_event('gmail','message-1')
        self.assertEqual(repaired['outcome'],'replayed')
        self.assertEqual((self.root/accepted['raw_path']).read_bytes(),raw)
        self.assertIn('trust_zone: external',(self.root/accepted['summary_path']).read_text())
        head=self.git('rev-parse','HEAD')
        self.assertEqual(self.service.replay_connector_event('gmail','message-1')['outcome'],'already_applied')
        self.assertEqual(self.git('rev-parse','HEAD'),head);self.assertEqual(len(self.refreshes),2)

    def test_replay_failed_commit_restores_missing_summary_and_retries(self):
        accepted=self.ingest();(self.root/accepted['summary_path']).unlink()
        before=self.snapshot();self.fail_commit=True
        with self.assertRaisesRegex(RuntimeError,'commit failed'):self.service.replay_connector_event('gmail','message-1')
        self.assertEqual(self.snapshot(),before);self.assertEqual(len(self.refreshes),1)
        self.fail_commit=False
        self.assertEqual(self.service.replay_connector_event('gmail','message-1')['outcome'],'replayed')

    def test_raw_metadata_tampering_and_symlinks_prevent_replay(self):
        accepted=self.ingest();raw=self.root/accepted['raw_path']
        raw.write_text(raw.read_text().replace('privacy: personal','privacy: public'))
        # YAML uses plain or quoted scalars depending on the field: replace the exact fixture value too.
        raw.write_text(raw.read_text().replace('privacy: "personal"','privacy: "public"'))
        result=self.service.replay_connector_event('gmail','message-1')
        self.assertEqual(result['reason'],'source_body_unavailable')
        raw.unlink(); target=self.write('outside.md','outside evidence');raw.symlink_to(target)
        with self.assertRaisesRegex(ValueError,'symlink'):self.service.replay_connector_event('gmail','message-1')
        self.assertEqual(target.read_text(),'outside evidence')

    def test_disabled_writes_and_status_are_read_only(self):
        self.enabled=False;before=self.snapshot();head=self.git('rev-parse','HEAD')
        with self.assertRaises(ValueError):self.ingest()
        with self.assertRaises(ValueError):self.service.replay_connector_event('gmail','message-1')
        self.assertEqual(self.reader.status('gmail','unknown')['status'],'missing')
        self.assertEqual(self.snapshot(),before);self.assertEqual(self.git('rev-parse','HEAD'),head)

    def test_concurrent_identical_events_commit_once(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:self.ingest(),range(2)))
        self.assertEqual(sorted(r['outcome'] for r in results),['accepted','duplicate'])
        self.assertEqual(self.git('rev-list','--count','HEAD'),'2')
        self.assertEqual(len(self.refreshes),1)
