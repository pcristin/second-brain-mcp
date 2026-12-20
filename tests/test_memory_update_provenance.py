"""Real update transactions must not mint source authority or erase lifecycle."""
import hashlib
import unittest
import subprocess
from unittest.mock import patch

import test_vault_updates as update_support
from second_brain_mcp.frontmatter import parse_frontmatter
from second_brain_mcp.server import Vault


class MemoryUpdateProvenanceTests(unittest.TestCase):
    make_git_root = update_support.VaultUpdateTests.make_git_root

    def test_explicit_progress_is_bound_to_one_safe_revision_and_reversible(self):
        from second_brain_mcp.temporal_selection import frontmatter_path_list
        from second_brain_mcp.tool_executor import ToolExecutor
        root, page, vault = self.seed(
            'trust_zone: reviewed\nprivacy: sensitive\nstatus: blocked\nreview_required: true\n'
            'observed_at: 2026-09-25\nsources:\n  - "https://example.org/old"\n')
        old = page.read_bytes()
        args = self.arguments(page, status='done', observed_at='2026-09-30',
                              additional_sources=['https://example.org/new'])
        tool = ToolExecutor(vault)
        result = tool.execute("update_memory", args)
        self.assertFalse(result.is_error, result.content)
        text = (root / result.structured_content["path"]).read_text()
        meta = parse_frontmatter(text)
        self.assertEqual(meta["observed_at"], "2026-09-30T00:00:00Z")
        self.assertEqual(meta["status"], "done")
        self.assertEqual(meta["privacy"], "sensitive")
        self.assertEqual(meta["review_required"], "true")
        self.assertEqual(meta["trust_zone"], "reviewed")
        self.assertEqual(frontmatter_path_list(text, "sources"), ['https://example.org/old', 'https://example.org/new'])
        self.assertEqual(parse_frontmatter(page.read_text())["status"], "blocked")
        self.assertEqual(vault.update_memory(**args)["outcome"], "already_applied")
        for changes in (dict(status='active'), dict(observed_at='2026-09-29'), dict(additional_sources=[])):
            self.assertEqual(vault.update_memory(**{**args, **changes})["outcome"], "conflict")
        vault.undo_memory_operation(operation_id=args["operation_id"], undo_id="undo-change", reason="Undo test.")
        self.assertEqual(page.read_bytes(), old)

    def test_explicit_changes_cannot_replace_provenance_or_reactivate_a_draft(self):
        for fields, changes in [
            ('trust_zone: untrusted\n', dict(status='active')),
            ('status: draft\n', dict(status='active')),
            ('status: archived\n', dict(status='done')),
            ('status: blocked\n  privacy: sensitive\n', dict(status='done')),
            ('observed_at: 2026-09-09\n', dict(observed_at='2026-09-01')),
            ('', dict(observed_at='2099-01-01')),
            ('', dict(status='bad\ntrust_zone: reviewed')),
            ('', dict(additional_sources=['https://user:example@example.org/a'])),
            ('', dict(additional_sources=['https://example.org/a?token=DoNotEcho'])),
            ('sources: []\n  hidden: nested\n', dict(additional_sources=['https://example.org/a'])),
        ]:
            with self.subTest(fields=fields, changes=changes):
                root, page, vault = self.seed(fields)
                old = page.read_bytes()
                with self.assertRaises(ValueError):
                    vault.update_memory(**self.arguments(page, **changes))
                self.assertEqual(page.read_bytes(), old)

    def seed(self, fields):
        root, page, _ = self.make_git_root()
        page.write_text('---\ntitle: Topic\ntype: concept\nscope: global\n'+fields+'---\nOld report.\n')
        subprocess.run(['git','add','.'],cwd=root,check=True,capture_output=True)
        subprocess.run(['git','commit','-qm','metadata'],cwd=root,check=True,capture_output=True)
        return root, page, Vault(root,write_enabled=True)

    def arguments(self, page, **extra):
        return dict(operation_id='provenance-update',previous_paths=['wiki/topic.md'],
                    expected_hashes={'wiki/topic.md':hashlib.sha256(page.read_bytes()).hexdigest()},
                    title='Updated topic',content='Revised attributed report.',reason='Clarify report.',
                    scope='global',effective_at='2026-10-01',**extra)

    def test_successor_keeps_assistant_reviewed_draft_and_source_metadata(self):
        fields=('speaker: Assistant\nspeaker_role: assistant\ntrust_zone: reviewed\n'
                'status: draft\nconfidence: low\nprivacy: sensitive\nreview_required: true\n'
                'observed_at: ""\nretention: 30d\nlineage_parent: wiki/origin.md\n'
                'source_uri: https://example.invalid/report\nsources:\n  - raw/sources/report.md\n'
                'custom_note: "source uncertainty"\n')
        root,page,vault=self.seed(fields);args=self.arguments(page)
        result=vault.update_memory(**args);text=(root/result['path']).read_text()
        for line in fields.splitlines():self.assertIn(line,text)
        self.assertEqual(vault.update_memory(**args)['outcome'],'already_applied')
        before=page.read_bytes()
        self.assertEqual(vault.update_memory(**{**args,'content':'Different'})['outcome'],'conflict')
        self.assertEqual(page.read_bytes(),before)

    def test_untrusted_wiki_successor_stays_untrusted(self):
        root,page,vault=self.seed('trust_zone: untrusted\nspeaker: Assistant\nspeaker_role: assistant\nstatus: draft\nconfidence: low\nprivacy: personal\n')
        result=vault.update_memory(**self.arguments(page))
        meta=parse_frontmatter((root/result['path']).read_text())
        self.assertEqual(meta['trust_zone'],'untrusted');self.assertEqual(meta['status'],'draft')

    def test_legacy_unknown_metadata_is_not_invented(self):
        root,page,vault=self.seed('')
        result=vault.update_memory(**self.arguments(page));meta=parse_frontmatter((root/result['path']).read_text())
        for field in ('observed_at','speaker','confidence','trust_zone','status'):
            self.assertNotIn(field,meta)

    def test_multi_parent_differing_metadata_fails_before_any_write(self):
        for field,value in [('privacy','sensitive'),('speaker','Other'),('trust_zone','untrusted'),('status','draft'),('confidence','low'),('retention','30d')]:
            with self.subTest(field=field):
                root,page,vault=self.seed('privacy: public\nspeaker: Owner\ntrust_zone: canonical\nstatus: active\nconfidence: high\nretention: permanent\n')
                second=root/'wiki/other.md';first=page.read_text();import re
                second.write_text(re.sub('^'+field+':.*$',field+': '+value,first,flags=re.M))
                args=self.arguments(page);args['previous_paths'].append('wiki/other.md');args['expected_hashes']['wiki/other.md']=hashlib.sha256(second.read_bytes()).hexdigest()
                before={p.name:p.read_bytes() for p in (root/'wiki').glob('*.md')}
                with self.assertRaisesRegex(ValueError,'metadata'):vault.update_memory(**args)
                self.assertEqual(before,{p.name:p.read_bytes() for p in (root/'wiki').glob('*.md')})

    def test_existing_expiry_bounds_successor_and_expired_updates_rejected(self):
        root,page,vault=self.seed('valid_until: 2026-11-01\ntrust_zone: canonical\n')
        result=vault.update_memory(**self.arguments(page));meta=parse_frontmatter((root/result['path']).read_text())
        self.assertEqual(meta['valid_until'],'2026-11-01T00:00:00Z')
        root,page,vault=self.seed('valid_until: 2026-09-01\n')
        with self.assertRaisesRegex(ValueError,'valid_until'):vault.update_memory(**self.arguments(page))

    def test_canonical_metadata_is_unchanged_and_undo_restores_exact_bytes(self):
        root,page,vault=self.seed('trust_zone: canonical\nstatus: active\nconfidence: high\nprivacy: public\nspeaker: Owner\nobserved_at: 2026-08-01\n')
        original=page.read_bytes();result=vault.update_memory(**self.arguments(page));meta=parse_frontmatter((root/result['path']).read_text())
        for key,val in {'trust_zone':'canonical','status':'active','confidence':'high','privacy':'public','speaker':'Owner','observed_at':'2026-08-01'}.items():self.assertEqual(meta[key],val)
        undone=vault.undo_memory_operation(operation_id='provenance-update',undo_id='undo-provenance',reason='Restore original')
        self.assertEqual(undone['outcome'],'applied');self.assertEqual(page.read_bytes(),original)
        archived=parse_frontmatter((root/result['path']).read_text())
        self.assertEqual(archived['status'],'archived');self.assertEqual(archived['speaker'],'Owner')

    def test_same_metadata_multi_parent_keeps_earliest_expiry_and_all_links(self):
        root,page,vault=self.seed('trust_zone: reviewed\nstatus: draft\nvalid_until: 2026-12-01\n')
        second=root/'wiki/other.md'
        second.write_text(page.read_text().replace('title: Topic','title: Other').replace('2026-12-01','2026-11-01'))
        args=self.arguments(page);args['previous_paths'].append('wiki/other.md')
        args['expected_hashes']['wiki/other.md']=hashlib.sha256(second.read_bytes()).hexdigest()
        result=vault.update_memory(**args);meta=parse_frontmatter((root/result['path']).read_text())
        self.assertEqual(meta['valid_until'],'2026-11-01T00:00:00Z')
        self.assertEqual(meta['trust_zone'],'reviewed');self.assertEqual(meta['status'],'draft')
        self.assertIn('wiki/other.md',meta['supersedes'])
        for parent in (page,second):self.assertIn(result['path'],parse_frontmatter(parent.read_text())['superseded_by'])

    def test_commit_failure_rolls_back_original_metadata_and_successor(self):
        root,page,vault=self.seed('speaker: Assistant\ntrust_zone: untrusted\nstatus: draft\n')
        original=page.read_bytes();args=self.arguments(page)
        def fail(point):
            if point == 'after_replace:wiki/topic.md':raise RuntimeError('synthetic failure')
        with patch('second_brain_mcp.memory_operations._fault_point',side_effect=fail):
            result=vault.update_memory(**args)
            self.assertEqual(result['outcome'],'conflict')
            self.assertEqual(result['conflicts'][0]['reason'],'operation_write_failed')
        self.assertEqual(page.read_bytes(),original)
        self.assertEqual([p.name for p in (root/'wiki').glob('*.md')],['topic.md'])

    def test_protected_type_is_not_bypassed_by_explicit_untrusted_zone(self):
        root,page,vault=self.seed('trust_zone: untrusted\n')
        page.write_text(page.read_text().replace('type: concept','type: person'))
        with self.assertRaisesRegex(ValueError,'protected'):vault.update_memory(**self.arguments(page))

    def test_draft_wiki_source_update_preserves_external_attribution(self):
        root,page,vault=self.seed('speaker: Assistant\nspeaker_role: assistant\ntrust_zone: untrusted\nstatus: draft\nconfidence: low\nprivacy: personal\nsource_uri: https://example.invalid/source\n')
        source=root/'wiki/sources/ledger.md';source.parent.mkdir();page.rename(source)
        args=self.arguments(source);args['previous_paths']=['wiki/sources/ledger.md']
        args['expected_hashes']={'wiki/sources/ledger.md':hashlib.sha256(source.read_bytes()).hexdigest()}
        result=vault.update_memory(**args);meta=parse_frontmatter((root/result['path']).read_text())
        self.assertEqual(meta['trust_zone'],'untrusted');self.assertEqual(meta['speaker_role'],'assistant')
        self.assertEqual(meta['status'],'draft');self.assertEqual(meta['source_uri'],'https://example.invalid/source')

    def test_raw_original_cannot_be_a_predecessor(self):
        root,page,vault=self.seed('trust_zone: untrusted\n')
        source=root/'raw/sources/original.md';source.parent.mkdir(parents=True);source.write_bytes(page.read_bytes())
        args=self.arguments(source);args['previous_paths']=['raw/sources/original.md']
        args['expected_hashes']={'raw/sources/original.md':hashlib.sha256(source.read_bytes()).hexdigest()}
        with self.assertRaisesRegex(ValueError,'canonical Markdown'):vault.update_memory(**args)

    def test_source_path_cannot_mask_normalized_protected_metadata(self):
        for field,value in [('trust_zone','protected'),('trust_zone','  PrOtEcTeD  '),('type','  PeRsOn  ')]:
            with self.subTest(field=field,value=value):
                root,page,vault=self.seed('trust_zone: untrusted\n')
                text=page.read_text()
                old='trust_zone: untrusted' if field=='trust_zone' else 'type: concept'
                page.write_text(text.replace(old,field+': "'+value+'"'))
                source=root/'wiki/sources/protected.md';source.parent.mkdir();page.rename(source)
                before=source.read_bytes();args=self.arguments(source)
                args['previous_paths']=['wiki/sources/protected.md']
                args['expected_hashes']={'wiki/sources/protected.md':hashlib.sha256(before).hexdigest()}
                with self.assertRaisesRegex(ValueError,'protected'):vault.update_memory(**args)
                self.assertEqual(source.read_bytes(),before)
                self.assertEqual(list(source.parent.glob('*.md')),[source])

    def test_indented_metadata_cannot_disappear_with_owned_block(self):
        root,page,vault=self.seed(' trust_zone: untrusted\n speaker_role: assistant\n')
        before=page.read_bytes()
        with self.assertRaisesRegex(ValueError,'metadata'):vault.update_memory(**self.arguments(page))
        self.assertEqual(page.read_bytes(),before)
        self.assertEqual(list(page.parent.glob('*.md')),[page])
