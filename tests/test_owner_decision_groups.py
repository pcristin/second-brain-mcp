"""Owner summaries never promote routine uncertainty into a decision."""
import json
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from second_brain_mcp.owner_decision_groups import project_triage_proposals, owner_decision_groups
from second_brain_mcp.triage_review_selection import ROUTING_VERSION

A = '11111111-1111-4111-8111-111111111111'
B = '22222222-2222-4222-8222-222222222222'


class Store:
    def __init__(self, proposals):
        self.proposals = proposals
        self.states = {}
    def get_state(self, key, default=None):
        return self.states.get(key, default)
    def all_proposals(self, **kwargs):
        return self.proposals


class OwnerDecisionGroupsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.write('wiki/projects/atlas.md', f'''---
title: Atlas Project
entity_kind: project_definition
project_id: {A}
privacy: personal
status: active
scope: atlas
aliases_json: ["Atlas alias"]
definition_paths_json: []
---
Definition.
''')

    def write(self, path, text):
        target = self.root/path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def proposal(self, identity, path, target='wiki/target.md', action='conflict_review'):
        return {'proposal_id':identity,'path':path,'target_path':target,
                'active':True,'action':action,'eligible':False,'reasons':['conflict'],
                'required_questions':['relationship'],
                'decision':{'answers':{'relationship':{'confidence':.3,'selected_probability':.6}}},
                'input_fingerprint':path,'candidate_fingerprints':{target:target},
                'lifecycle':{'status':'active'},'review_id':identity[:16]}

    def test_scope_uses_alias_and_membership_not_path_substring(self):
        membership=json.dumps([{'project_id':A,'citations':[]}])
        self.write('wiki/neutral.md', '---\ntitle: Neutral\nproject_memberships_json: '+json.dumps(membership)+'\n---\n')
        self.write('wiki/atlas-unrelated.md', '---\ntitle: Another project\nscope: elsewhere\n---\n')
        proposals=[self.proposal('a'*64,'wiki/neutral.md'),self.proposal('b'*64,'wiki/atlas-unrelated.md')]
        for identity in ('atlas','Atlas alias',A,'wiki/projects/atlas.md'):
            selected, context=project_triage_proposals(self.root,proposals,identity)
            self.assertEqual([p['proposal_id'] for p in selected],['a'*64])
            self.assertEqual(context['scope_resolution']['status'],'found')
        selected,_=project_triage_proposals(self.root,proposals,'atl')
        self.assertEqual(selected,[])

    def test_scope_without_catalog_definition_matches_only_exact_metadata(self):
        self.write('wiki/opaque.md','---\ntitle: Explicit\nscope: legacy\n---\n')
        p=self.proposal('a'*64,'wiki/opaque.md')
        self.assertEqual(project_triage_proposals(self.root,[p],'legacy')[0],[p])
        self.assertEqual(project_triage_proposals(self.root,[p],'lega')[0],[])

    def test_ambiguous_scope_does_not_mix_projects(self):
        self.write('wiki/projects/other.md',f'''---
title: Other
entity_kind: project_definition
project_id: {B}
scope: atlas
aliases_json: []
definition_paths_json: []
---
''')
        p=dict(self.proposal('a'*64,'wiki/a.md'),project_id=A)
        selected,context=project_triage_proposals(self.root,[p],'atlas')
        self.assertEqual(selected,[])
        self.assertEqual(context['scope_resolution']['status'],'ambiguous')
        self.assertEqual(project_triage_proposals(self.root,[p],A)[0],[p])

    def test_membership_change_changes_projection_snapshot(self):
        self.write('wiki/a.md','---\ntitle: A\nscope: atlas\n---\n')
        p=self.proposal('a'*64,'wiki/a.md')
        _,before=project_triage_proposals(self.root,[p],'atlas')
        self.write('wiki/a.md','---\ntitle: A\nscope: elsewhere\n---\n')
        selected,after=project_triage_proposals(self.root,[p],'atlas')
        self.assertEqual(selected,[])
        self.assertNotEqual(before['snapshot_sha256'],after['snapshot_sha256'])

    def test_only_real_owner_judgments_group_and_symmetric_pairs_deduplicate(self):
        a=self.proposal('a'*64,'wiki/a.md','wiki/b.md')
        b=self.proposal('b'*64,'wiki/b.md','wiki/a.md')
        routine=self.proposal('c'*64,'wiki/c.md',action='membership')
        unknown=self.proposal('d'*64,'wiki/d.md')
        historical=self.proposal('e'*64,'wiki/e.md')
        inactive=dict(self.proposal('f'*64,'wiki/f.md'),active=False)
        store=Store([a,b,routine,unknown,historical,inactive])
        for p in (a,b,routine,historical,inactive):
            store.states['owner_assessment:'+p['proposal_id']]={'routing_version':ROUTING_VERSION,'choice':'owner_judgment','confidence':.3,'selected_probability':.6}
        store.states['owner_assessment:'+historical['proposal_id']]['choice']='historical_record'
        result=owner_decision_groups(store.proposals,store,limit=5)
        self.assertEqual(result['total_decisions'],1)
        self.assertEqual(len(result['groups']),1)
        group=result['groups'][0]
        self.assertEqual(group['kind'],'conflict')
        self.assertEqual(group['decisions'][0]['proposal_id'],a['proposal_id'])
        self.assertTrue(result['complete'])

    def test_bounded_group_summary_retains_accurate_counts(self):
        proposals=[self.proposal(str(n)*64,'wiki/'+str(n)+'.md') for n in range(3)]
        store=Store(proposals)
        for p in proposals:
            store.states['owner_assessment:'+p['proposal_id']]={'routing_version':ROUTING_VERSION,'choice':'owner_judgment','confidence':.3,'selected_probability':.6}
        result=owner_decision_groups(proposals,store,limit=1)
        self.assertEqual(result['total_decisions'],3)
        self.assertEqual(len(result['groups'][0]['decisions']),1)
        self.assertEqual(result['groups'][0]['remaining_count'],2)
        self.assertFalse(result['complete'])


    def test_groups_separate_canonical_projects_and_explicit_unassigned(self):
        self.write('wiki/projects/beacon.md', f"""---
title: Beacon Project
entity_kind: project_definition
project_id: {B}
privacy: personal
status: active
scope: beacon
aliases_json: []
definition_paths_json: []
---
Definition.
""")
        self.write('wiki/one.md','---\ntitle: Atlas fact\nscope: atlas\n---\n')
        membership=json.dumps([{'project_id':B,'citations':[]}])
        self.write('wiki/two.md','---\ntitle: Beacon fact\nproject_memberships_json: '+json.dumps(membership)+'\n---\n')
        self.write('wiki/three.md','---\ntitle: Unknown fact\n---\n')
        proposals=[self.proposal(str(n)*64,path) for n,path in enumerate(('wiki/one.md','wiki/two.md','wiki/three.md'))]
        store=Store(proposals)
        for p in proposals:
            store.states['owner_assessment:'+p['proposal_id']]={'routing_version':ROUTING_VERSION,'choice':'owner_judgment','confidence':.3,'selected_probability':.6}
        result=owner_decision_groups(proposals,store,root=self.root,limit=1)
        groups={g['project_id']:g for g in result['groups']}
        self.assertEqual(set(groups),{A,B,''})
        self.assertEqual(result['total_groups'],3)
        self.assertEqual(result['total_decisions'],3)
        self.assertTrue(result['complete'])
        self.assertEqual(groups[A]['project_name'],'Atlas Project')
        self.assertEqual(groups[B]['project_name'],'Beacon Project')
        self.assertEqual(groups['']['project_name'],'Unassigned')
        self.assertEqual(groups[A]['decisions'][0]['project_id'],A)
        self.assertEqual(groups[B]['decisions'][0]['project_id'],B)
        scoped,context=project_triage_proposals(self.root,proposals,'Atlas alias')
        result=owner_decision_groups(scoped,store,root=self.root,project_id=context['scope_resolution']['project_id'])
        self.assertEqual([g['project_id'] for g in result['groups']],[A])

    def test_group_evidence_is_hash_checked_and_sensitive_text_is_not_exposed(self):
        self.write('wiki/a.md','---\ntitle: Current\nprivacy: personal\n---\nThe backup works.\n')
        self.write('wiki/b.md','---\ntitle: Private\nprivacy: sensitive\n---\nPrivate factual detail.\n')
        p=self.proposal('a'*64,'wiki/a.md','wiki/b.md')
        p['source_hashes']={'wiki/a.md':hashlib.sha256((self.root/'wiki/a.md').read_bytes()).hexdigest()}
        p['candidate_hashes']={'wiki/b.md':hashlib.sha256((self.root/'wiki/b.md').read_bytes()).hexdigest()}
        store=Store([p])
        store.states['owner_assessment:'+p['proposal_id']]={'routing_version':ROUTING_VERSION,'choice':'owner_judgment','confidence':.3,'selected_probability':.6}
        result=owner_decision_groups([p],store,root=self.root)
        evidence=result['groups'][0]['decisions'][0]['evidence']
        self.assertEqual(evidence[0]['excerpt'],'The backup works.')
        self.assertNotIn('Private factual detail',evidence[1]['excerpt'])
        self.write('wiki/a.md','---\ntitle: Current\n---\nLater modified evidence.\n')
        result=owner_decision_groups([p],store,root=self.root)
        self.assertIn('Evidence has changed',result['groups'][0]['decisions'][0]['evidence'][0]['excerpt'])

    def test_service_contract_and_scope_cursor_invalidation(self):
        from jsonschema import Draft202012Validator
        from second_brain_mcp.vault_triage import TriageReadService
        from second_brain_mcp.triage_store import DB_REL
        from second_brain_mcp.tool_contracts_triage import TRIAGE_OUTPUT_SCHEMAS
        proposals=[]
        for n in range(2):
            path=f'wiki/note{n}.md'
            self.write(path,'---\ntitle: Note\nscope: atlas\n---\n')
            proposals.append(self.proposal(str(n)*64,path))
        store=Store(proposals)
        db=self.root/DB_REL
        db.parent.mkdir(parents=True,exist_ok=True)
        db.touch()
        service=TriageReadService(self.root,None)
        with patch('second_brain_mcp.vault_triage.TriageStore',return_value=store):
            first=service.preview_triage(scope='Atlas alias',limit=1)
            self.assertEqual(len(first['proposals']),1)
            self.assertEqual(first['owner_decisions']['total_decisions'],0)
            self.assertEqual(list(Draft202012Validator(TRIAGE_OUTPUT_SCHEMAS['preview_triage']).iter_errors(first)),[])
            self.assertEqual(len(service.preview_triage(scope='Atlas alias',limit=2,cursor=first['next_cursor'])['proposals']),1)
            self.write('wiki/note1.md','---\ntitle: Note\nscope: elsewhere\n---\n')
            with self.assertRaisesRegex(ValueError,'stale_triage_cursor'):
                service.preview_triage(scope='Atlas alias',limit=1,cursor=first['next_cursor'])

    def test_empty_read_does_not_create_ledger_and_validates_contract(self):
        from jsonschema import Draft202012Validator
        from second_brain_mcp.vault_triage import TriageReadService
        from second_brain_mcp.triage_store import DB_REL
        from second_brain_mcp.tool_contracts_triage import TRIAGE_OUTPUT_SCHEMAS
        result=TriageReadService(self.root,None).preview_triage(scope='Atlas alias')
        self.assertEqual(result['proposals'],[])
        self.assertEqual(result['owner_decisions']['groups'],[])
        self.assertFalse((self.root/DB_REL).exists())
        self.assertEqual(list(Draft202012Validator(TRIAGE_OUTPUT_SCHEMAS['preview_triage']).iter_errors(result)),[])


if __name__ == '__main__':unittest.main()
