import json
from triage_test_support import GitVaultTestCase
from second_brain_mcp.frontmatter import parse_frontmatter


class StorageMigrationTests(GitVaultTestCase):
    config = {"projects": {"Orchard Lab": ["ORCHARD_LAB"], "Seed Library": []}}

    def test_explicit_project_only_preserves_body_scope_and_second_plan_empty(self):
        from second_brain_mcp.storage_migration import plan_storage
        body='\n# ORCHARD_LAB work\n\nExact original body.\n'
        self.write('wiki/projects/work.md','---\ntitle: ORCHARD_LAB work\ntype: project\nscope: ORCHARD_LAB PR 15\nprivacy: personal\ntrust_zone: canonical\n---\n'+body)
        self.write('wiki/projects/ambiguous.md','---\ntitle: ORCHARD_LAB and Seed Library\ntype: project\nprivacy: personal\n---\nBoth.\n')
        changes,stats=plan_storage(self.root, config=self.config)
        changed={x.path:x for x in changes}
        self.assertNotIn('wiki/projects/ambiguous.md',changed)
        text=changed['wiki/projects/work.md'].after.decode();meta=parse_frontmatter(text)
        self.assertEqual(meta['scope'],'ORCHARD_LAB PR 15')
        self.assertTrue(text.endswith(body))
        self.assertTrue(json.loads(meta['project_memberships_json']))
        for change in changes:self.write(change.path,change.after)
        self.assertEqual(plan_storage(self.root, config=self.config)[0],[])

    def test_split_preserves_exact_body_and_privacy(self):
        from second_brain_mcp.storage_migration import split_catalog
        from second_brain_mcp.gardening_renderers import parse_page
        body='\n# Catalog\n'+''.join('### Entry '+str(i)+'\n'+'я'*500+'\n\n' for i in range(20))
        text='---\ntitle: Catalog\ntype: project\nprivacy: sensitive\n---\n'+body
        changes=split_catalog('wiki/projects/catalog.md',text)
        pieces=[c for c in changes if c.path!='wiki/projects/catalog.md']
        self.assertEqual(''.join(parse_page(c.after.decode())[2] for c in pieces),body)
        self.assertTrue(all(len(c.after)<=10000 for c in pieces))
        self.assertTrue(all(parse_frontmatter(c.after.decode())['privacy']=='sensitive' for c in changes))
        self.assertEqual(split_catalog('wiki/projects/catalog.md',changes[-1].after.decode()),[])

    def test_recoverable_compaction_and_stale_preimage_guard(self):
        from second_brain_mcp.storage_maintenance import compact_review_store
        from second_brain_mcp.memory_operations import FileChange,apply_operation
        self.write('reviews/inbox.md','# Inbox\n\n## Done\n\n- Status: resolved\n- Context: keep evidence\n')
        self.write('reviews/resolved.md','# Resolved\n')
        self.git('add','.');self.git('commit','-qm','review fixture')
        result=compact_review_store(self.root)
        self.assertEqual(result['outcome'],'applied')
        self.assertNotIn('## Done',(self.root/'reviews/inbox.md').read_text())
        self.assertIn('keep evidence',(self.root/'reviews/resolved.md').read_text())
        self.assertEqual(compact_review_store(self.root)['outcome'],'unchanged')
        stale=apply_operation(self.root,operation_id='stale-maintenance',kind='gardening',changes=[FileChange('reviews/inbox.md','0'*64,b'# Different\n')],metadata={})
        self.assertEqual(stale['outcome'],'conflict')

    def test_archive_rotation_preserves_public_review_lookup(self):
        from second_brain_mcp.storage_maintenance import maintain_storage
        rid='a'*16
        full='## Complete\n\n- Review ID: '+rid+'\n- Status: resolved\n- Context: '+('retained evidence '*8000)+'\n'
        self.write('reviews/inbox.md','# Inbox\n\n'+full)
        self.write('reviews/resolved.md','# Resolved Reviews\n\n## Earlier receipt\n\n- Review ID: '+rid+'\n- Resolution: done\n')
        self.git('add','.');self.git('commit','-qm','review fixture')
        maintain_storage(self.root)
        self.assertLess((self.root/'reviews/resolved.md').stat().st_size,128000)
        found=self.vault.list_reviews(review_id=rid,status='all')
        self.assertEqual(len(found['items']),1)
        raw=self.vault.list_reviews(status='all',include_raw=True)
        self.assertEqual(raw['resolved'],(self.root/'reviews/resolved.md').read_text())
        snapshot=self.vault._garden_review_page('',include_raw=True)
        self.assertEqual(snapshot[0]['queue_fingerprint'],snapshot[-1])
        self.assertIn('retained evidence',found['items'][0]['context'])
        self.assertEqual(maintain_storage(self.root)['reviews']['outcome'],'unchanged')

    def test_public_catalog_migration_is_idempotent_with_membership(self):
        from second_brain_mcp.storage_migration import plan_storage
        name='wiki/projects/orchard-lab-migrated-memory-catalog-test.md'
        self.write(name,'---\ntitle: ORCHARD_LAB catalog\ntype: project\nprivacy: personal\ntrust_zone: canonical\n---\n# Catalog\n'+('### Entry\nText\n'*1500))
        changes,_=plan_storage(self.root, config=self.config)
        for change in changes:self.write(change.path,change.after)
        self.assertTrue(parse_frontmatter((self.root/name).read_text())['project_memberships_json'])
        self.assertEqual(plan_storage(self.root, config=self.config)[0],[])

    def test_temporal_policy_and_predecessors_commit_in_one_batch(self):
        from scripts.migrate_storage_structure import migrate
        from second_brain_mcp.memory_operation_journal import read_manifest
        old='wiki/decisions/demo-seed-index.md'
        immediate='wiki/decisions/demo-seed-index-update.md'
        policy='wiki/decisions/demo-seed-index-policy.md'
        for path in [old,immediate]:self.write(path,'---\ntitle: Seed Library indexing\ntype: decision\nprivacy: personal\ntrust_zone: canonical\n---\nHistorical requirement.\n')
        for i in range(110):self.write(f'wiki/projects/{i:03d}.md',f'---\ntitle: Seed Library work {i}\ntype: project\nprivacy: personal\ntrust_zone: canonical\n---\nEvidence.\n')
        self.git('add','.');self.git('commit','-qm','policy and projects')
        config = {**self.config, "policy": {
            "path": policy, "predecessors": [old, immediate], "title": "Seed index",
            "scope": "orchard", "effective": "2025-02-01", "body": "Sort seed packets by season."}}
        preview = migrate(self.root, config=config)
        result = migrate(self.root, True, config=config, preview_id=preview["preview_id"])
        groups=[{c['path'] for c in read_manifest(self.root,op['operation_id'])['changes']} for op in result['operations']]
        self.assertTrue(any({old,immediate,policy}<=group for group in groups))

        self.assertEqual(migrate(self.root, config=config)["changed_files"], 0)

    def test_local_config_is_opt_in_and_invalid_paths_fail(self):
        from second_brain_mcp.storage_migration import plan_storage
        self.write("wiki/projects/example.md", "---\ntitle: ORCHARD_LAB\ntype: project\n---\nExample.\n")
        self.assertEqual(plan_storage(self.root)[1]["projects"], {})
        with self.assertRaises(ValueError):
            plan_storage(self.root, config={"projects": {"Orchard": "bad"}})
        with self.assertRaises(ValueError):
            plan_storage(self.root, config={"policy": {"path": "../private.md",
                "predecessors": ["wiki/decisions/a.md"], "title": "Plan",
                "scope": "test", "effective": "2025-01-01", "body": "Plant seeds."}})
