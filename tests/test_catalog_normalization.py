"""Saved migrations preserve source bytes and fail closed on edits."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from second_brain_mcp.frontmatter import parse_frontmatter, strip_frontmatter


class NormalizationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); (self.root/'wiki').mkdir()
        self.git('init','-q','--initial-branch=main'); self.git('config','user.name','Test'); self.git('config','user.email','test@example.invalid')
        self.before='---\r\ntitle: Deployment\r\nstatus: active\r\nprivacy: personal\r\ncategories_json: \'["Технологии"]\'\r\ntags_json: \'["software-deployment", "novel-subject", "2026-11-07", "deployed"]\'\r\n---\r\nBody unchanged.\r\n'
        # Existing frontmatter uses JSON quoted scalar encoding.
        self.before=self.before.replace("'",'')
        (self.root/'wiki/page.md').write_bytes(self.before.encode())
        (self.root/'wiki/index.md').write_text('---\ntags_json: ["unknown"]\n---\nIndex')
        self.git('add','.'); self.git('commit','-qm','seed')

    def git(self,*args):
        return subprocess.run(['git',*args],cwd=self.root,check=True,capture_output=True,text=True).stdout.strip()

    def manifest(self,**kwargs):
        from second_brain_mcp.catalog_normalization import plan_wiki_normalization
        return plan_wiki_normalization(self.root,**kwargs)

    def test_deterministic_dry_run_preserves_metadata_body_and_proposals(self):
        first=self.manifest(); self.assertEqual(first,self.manifest())
        self.assertEqual(len(first['pages']),1)
        row=first['pages'][0]; self.assertEqual(row['labels']['tags'],['deployment'])
        self.assertIn('novel-subject',row['proposed']); self.assertIn('deployed',row['discarded'])
        self.assertEqual((self.root/'wiki/page.md').read_bytes(),self.before.encode())
        self.assertEqual(row['owned_after'],{})

    def test_apply_replay_and_undo(self):
        from second_brain_mcp.catalog_normalization import apply_wiki_normalization, undo_wiki_normalization
        manifest=self.manifest(); result=apply_wiki_normalization(self.root,manifest)
        after=(self.root/'wiki/page.md').read_bytes().decode()
        self.assertEqual(strip_frontmatter(after),strip_frontmatter(self.before))
        self.assertEqual(parse_frontmatter(after)['privacy'],'personal')
        self.assertEqual(result[0]['outcome'],'applied')
        self.assertEqual(apply_wiki_normalization(self.root,manifest)[0]['outcome'],'already_applied')
        undo_wiki_normalization(self.root,manifest)
        self.assertEqual((self.root/'wiki/page.md').read_bytes(),self.before.encode())

    def test_stale_target_preflights_all_before_mutating_and_rejects_tampered_manifest(self):
        from second_brain_mcp.catalog_normalization import apply_wiki_normalization
        manifest=self.manifest(); (self.root/'wiki/page.md').write_text('changed')
        with self.assertRaises(ValueError): apply_wiki_normalization(self.root,manifest)
        self.assertEqual(self.git('log','--format=%s'),'seed')
        manifest['pages'][0]['updates']['outcome']='done'
        with self.assertRaises(ValueError): apply_wiki_normalization(self.root,manifest)

    def test_resume_after_first_batch_with_exact_receipts(self):
        from second_brain_mcp.catalog_normalization import apply_wiki_normalization
        for name in ('second','third'):(self.root/f'wiki/{name}.md').write_bytes(self.before.encode())
        self.git('add','.'); self.git('commit','-qm','more')
        manifest=self.manifest(batch_size=2)
        from second_brain_mcp import catalog_normalization as module
        original=module.apply_operation; calls=[]
        def interrupt(*args,**kwargs):
            if calls: raise RuntimeError('interrupted')
            calls.append(1); return original(*args,**kwargs)
        from unittest.mock import patch
        with patch.object(module,'apply_operation',side_effect=interrupt):
            with self.assertRaises(RuntimeError): apply_wiki_normalization(self.root,manifest)
        result=apply_wiki_normalization(self.root,manifest)
        self.assertEqual(result[0]['outcome'],'already_applied'); self.assertEqual(result[1]['outcome'],'applied')

    def test_ownership_updates_only_previously_owned_matching_fields(self):
        from second_brain_mcp.triage_store import TriageStore
        from second_brain_mcp.catalog_normalization import apply_wiki_normalization,undo_wiki_normalization
        store=TriageStore(self.root);beforemeta=parse_frontmatter(self.before)
        store.set_state('owned_metadata:wiki/page.md',{'categories_json':beforemeta['categories_json'],
                                                    'tags_json':'manual changed value','unrelated':'preserve'})
        manifest=self.manifest();row=manifest['pages'][0]
        self.assertEqual(set(row['owned_after']),{'categories_json'})
        apply_wiki_normalization(self.root,manifest)
        owned=store.get_state('owned_metadata:wiki/page.md',{})
        self.assertEqual(owned['categories_json'],row['updates']['categories_json'])
        self.assertEqual(owned['tags_json'],'manual changed value');self.assertEqual(owned['unrelated'],'preserve')
        undo_wiki_normalization(self.root,manifest)
        self.assertEqual(store.get_state('owned_metadata:wiki/page.md',{})['categories_json'],beforemeta['categories_json'])

    def test_edit_between_preflight_and_lock_is_rejected(self):
        from contextlib import contextmanager
        from second_brain_mcp.catalog_normalization import apply_wiki_normalization
        manifest=self.manifest();root=self.root
        class RacingVault:
            @contextmanager
            def _canonical_mutation_lock(self):
                (root/'wiki/page.md').write_text('concurrent edit');yield
        with self.assertRaises(ValueError):apply_wiki_normalization(self.root,manifest,vault=RacingVault())
        self.assertEqual(self.git('log','--format=%s'),'seed')

    def test_preflight_includes_unchanged_inventory_entries(self):
        from second_brain_mcp.catalog_normalization import apply_wiki_normalization
        apply_wiki_normalization(self.root,self.manifest())
        unchanged=self.manifest();self.assertEqual(unchanged['pages'][0]['before_sha256'],unchanged['pages'][0]['after_sha256'])
        (self.root/'wiki/page.md').write_text('edited after dry run')
        with self.assertRaises(ValueError):apply_wiki_normalization(self.root,unchanged)

    def test_default_batches_are_manifest_bound_and_byte_bounded(self):
        from second_brain_mcp.catalog_normalization import _batches
        page=(self.root/'wiki/page.md').read_bytes()+b'x'*530000
        for name in ('large-one','large-two'):(self.root/f'wiki/{name}.md').write_bytes(page)
        plan=self.manifest();self.assertEqual(plan['batch_size'],25)
        batches=list(_batches(plan));self.assertGreaterEqual(len(batches),2)
        self.assertTrue(all(sum(r['after_bytes'] for r in rows)<=1048576 for _,rows in batches))

    def test_dry_run_reads_ownership_without_constructing_writable_store(self):
        from second_brain_mcp.triage_store import TriageStore
        store=TriageStore(self.root)
        store.set_state('owned_metadata:wiki/page.md',{'categories_json':parse_frontmatter(self.before)['categories_json']})
        from unittest.mock import patch
        with patch.object(TriageStore,'__init__',side_effect=AssertionError('dry run must be read only')):
            self.assertEqual(set(self.manifest()['pages'][0]['owned_after']),{'categories_json'})
