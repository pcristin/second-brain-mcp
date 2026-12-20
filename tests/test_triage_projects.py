import json
from second_brain_mcp.claim_extraction import extract_page_intelligence
from triage_test_support import GitVaultTestCase

class ProjectCatalogTests(GitVaultTestCase):
    def setUp(self):
        super().setUp()
        self.assertTrue(hasattr(self.vault, 'register_project'), 'stable project registration missing')

    def register(self, name='Atlas', op='register-atlas', **kw):
        return self.vault.register_project(name=name, operation_id=op, expected_hashes=kw.pop('expected_hashes', {}), **kw)

    def test_rename_keeps_project_id(self):
        first = self.register()['project']
        entity = extract_page_intelligence(first['path'], (self.root/first['path']).read_text()).entities[0]
        renamed = self.register('New Atlas', 'rename-atlas', project_id=first['project_id'], expected_hashes={first['path']:first['content_sha256']})['project']
        new_entity = extract_page_intelligence(renamed['path'], (self.root/renamed['path']).read_text()).entities[0]
        self.assertEqual(renamed['project_id'], first['project_id'])
        self.assertEqual(entity.entity_id, new_entity.entity_id)

    def test_unicode_alias_collision_after_rename(self):
        self.register(aliases=['Café'])
        self.register('Other', 'other', aliases=['Cafe\u0301'])
        from second_brain_mcp.project_catalog import load_project_catalog, resolve_project_identity
        resolved=resolve_project_identity('Cafe\u0301', load_project_catalog(self.root))
        self.assertEqual(resolved['status'], 'ambiguous')
        self.assertEqual(len(resolved['candidates']), 2)

    def test_history_pages_are_not_definitions(self):
        self.write('wiki/projects/history.md', '---\ntitle: Atlas history\ntype: project\nscope: atlas\n---\nA history note.\n')
        self.assertEqual(self.vault.list_projects()['projects'], [])

    def test_registration_replay(self):
        first=self.register()
        head=self.git('rev-parse','HEAD')
        second=self.register()
        self.assertEqual(first['project']['project_id'],second['project']['project_id'])
        self.assertTrue(second['operation']['already_applied'])
        self.assertEqual(head,self.git('rev-parse','HEAD'))

    def test_stale_reference_hash(self):
        self.write('wiki/existing.md','---\ntitle: Existing\ntype: project\n---\nOld.\n')
        self.git('add','.'); self.git('commit','-qm','existing')
        with self.assertRaisesRegex(ValueError,'stale_reference'):
            self.register(definition_paths=['wiki/existing.md'],expected_hashes={'wiki/existing.md':'0'*64})
        self.assertEqual(self.vault.list_projects()['projects'],[])

    def test_duplicate_ids_are_ambiguous(self):
        project=self.register()['project']
        self.write('wiki/projects/duplicate.md',(self.root/project['path']).read_bytes())
        from second_brain_mcp.project_catalog import load_project_catalog,resolve_project_identity
        result=resolve_project_identity(project['project_id'],load_project_catalog(self.root))
        self.assertEqual(result['status'],'ambiguous')

    def test_legacy_scope_resolution(self):
        self.write('wiki/legacy.md','---\ntitle: Legacy\ntype: project\nscope: legacy\n---\nLegacy.\n')
        self.assertNotIn('missing_project',self.vault.project_briefing('legacy')['warnings'])
        self.write('wiki/legacy-two.md','---\ntitle: Legacy two\ntype: project\nscope: legacy\n---\nLegacy.\n')
        self.assertIn('ambiguous_project',self.vault.project_briefing('legacy')['warnings'])

    def test_external_membership_does_not_promote_claims(self):
        project=self.register()['project']
        memberships=json.dumps([{'project_id':project['project_id'],'citations':['wiki/source.md']}])
        self.write('wiki/source.md','---\ntitle: External\ntype: source\ntrust_zone: external\nproject_memberships_json: '+json.dumps(memberships)+'\n---\nAtlas uses Unsafe.\n')
        result=self.vault.project_briefing(project['project_id'])
        self.assertEqual(result['current_decisions'],[])
        self.assertEqual((self.root/'wiki/source.md').read_text().count('trust_zone: external'),1)

    def test_protected_definition_cannot_be_replaced(self):
        project=self.register()['project']
        p=self.root/project['path']; p.write_text(p.read_text().replace('trust_zone: canonical','trust_zone: protected'))
        self.git('add','.'); self.git('commit','-qm','protect')
        with self.assertRaises(ValueError):
            self.register('New', 'rename',project_id=project['project_id'], expected_hashes={project['path']:self.hash(project['path'])})

    def test_membership_briefing_uses_stable_id(self):
        project=self.register()['project']
        memberships=json.dumps([{'project_id':project['project_id'],'citations':['wiki/decision.md']}])
        self.write('wiki/decision.md','---\ntitle: Atlas decision\ntype: decision\ntrust_zone: canonical\nproject_memberships_json: '+json.dumps(memberships)+'\n---\nAtlas uses SQLite.\n')
        result=self.vault.project_briefing(project['project_id'])
        self.assertGreater(result['coverage']['documents_in_scope'],1)
