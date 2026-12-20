import copy
import json
import unittest
from importlib.util import find_spec


def case():
    return {'id':'case','kind':'claim','claim':'The archive encrypts all files.',
            'as_of':'2026-10-19T12:00:00Z','documents':[
                {'id':'a','text':'The archive encrypts all files.','privacy':'public'},
                {'id':'b','text':'The gallery closes at noon.','privacy':'public'}]}


def row():
    return {'id':'a','assertion':'The archive encrypts all files.',
        'attribute':'file encryption','proposition':'supports_value',
        'identity':'same','attribute_match':'same','modality':'same',
        'conditions':'complete','time':'applicable','basis':'none',
        'explanation':'Explicit policy for the same archive and all files.',
        'quotes':[{'source_id':'a','text':'The archive encrypts all files.'}],
        'basis_quotes':[]}


def raw(body):
    from second_brain_mcp.reasoning_verifier import MODEL
    return {'status':'completed','model':MODEL,'output':[{'type':'message','role':'assistant',
        'content':[{'type':'output_text','text':json.dumps(body)}]}],
        'usage':{'input_tokens':100,'output_tokens':50}}


class RelationshipTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec('second_brain_mcp.source_relationships'),
                             'explicit source relationship checker is missing')
        from second_brain_mcp import source_relationships
        self.v=source_relationships

    def test_complete_aligned_assertions_derive_decisive_relationships(self):
        self.assertEqual(self.v.derive(row()),'supports')
        self.assertEqual(self.v.derive(row()|{'proposition':'opposes_value'}),'conflicts')

    def test_unknown_identity_partial_quantifier_and_unknown_time_never_resolve(self):
        for change in [{'identity':'unknown'},{'conditions':'partial'},
                       {'time':'unknown'},{'attribute_match':'unknown'},{'modality':'unknown'}]:
            self.assertEqual(self.v.derive(row()|change),'unresolved')

    def test_background_and_distinct_modalities_are_not_entailment(self):
        self.assertEqual(self.v.derive(row()|{'proposition':'background'}),'context')
        self.assertEqual(self.v.derive(row()|{'modality':'different'}),'context')
        self.assertEqual(self.v.derive(row()|{'attribute_match':'different'}),'context')

    def test_background_cannot_hide_unknown_material_bindings(self):
        for field in ['identity','attribute_match','modality','conditions','time']:
            self.assertEqual(self.v.derive(row()|{'proposition':'background',field:'unknown'}),'unresolved')
        self.assertEqual(self.v.derive(row()|{'proposition':'background','conditions':'partial'}),'context')

    def test_unrelated_sources_cannot_carry_unanchored_invented_assertions(self):
        req=self.v.build_request(case(),['a'],'checks')
        body={'considered_source_ids':['a','b'],'relationships':[
            row()|{'proposition':'unrelated','assertion':'The archive sells insurance.',
                   'attribute':'insurance sales','quotes':[]}]}
        self.assertFalse(self.v.assess(req,{'request_sha256':req['id'],'result':raw(body)})['contract_valid'])

    def test_exclusion_needs_corresponding_explicit_basis(self):
        for change in [{'identity':'separate'},{'conditions':'separate'},{'time':'excluded'}]:
            self.assertEqual(self.v.derive(row()|change),'unresolved')
        self.assertEqual(self.v.derive(row()|{'identity':'separate','basis':'explicit_scope'}),'excluded')
        self.assertEqual(self.v.derive(row()|{'time':'excluded','basis':'explicit_validity'}),'excluded')
        with self.assertRaises(ValueError):self.v.derive(row()|{'basis':'explicit_scope'})

    def test_partition_keeps_all_sources_and_binds_every_input(self):
        req=self.v.build_request(case(),['a'],'checks')
        state=json.loads(req['payload']['input'])
        self.assertEqual([d['id'] for d in state['sources']],['a','b'])
        self.assertEqual(state['target_source_ids'],['a'])
        self.assertNotIn('case',state)
        changed=case();changed['documents'][1]['text']='Different context.'
        self.assertNotEqual(req['id'],self.v.build_request(changed,['a'],'checks')['id'])
        with self.assertRaises(ValueError):self.v.build_request(case(),['a','a'],'checks')
        with self.assertRaises(ValueError):self.v.build_request(case(),['missing'],'checks')

    def test_contract_requires_full_context_accounting_and_own_quote(self):
        req=self.v.build_request(case(),['a'],'checks')
        body={'considered_source_ids':['a','b'],'relationships':[row()]}
        result=self.v.assess(req,{'request_sha256':req['id'],'result':raw(body)})
        self.assertTrue(result['contract_valid']);self.assertFalse(result['production_eligible'])
        self.assertEqual(result['relationships'][0]['relationship'],'supports')
        self.assertNotIn('confidence',result)
        for change in [{'considered_source_ids':['a']},
                       {'considered_source_ids':['a','a']},
                       {'relationships':[row()|{'quotes':[]}]},
                       {'relationships':[row()|{'quotes':[{'source_id':'b','text':'The archive encrypts all files.'}]}]}]:
            self.assertFalse(self.v.assess(req,{'request_sha256':req['id'],'result':raw(body|change)})['contract_valid'])

    def test_exclusion_basis_must_be_quoted_not_just_asserted(self):
        req=self.v.build_request(case(),['a'],'checks')
        r=row()|{'time':'excluded','basis':'explicit_supersession'}
        body={'considered_source_ids':['a','b'],'relationships':[r]}
        self.assertFalse(self.v.assess(req,{'request_sha256':req['id'],'result':raw(body)})['contract_valid'])

    def test_changed_receipt_refusal_and_unknown_fields_fail_closed(self):
        req=self.v.build_request(case(),['a'],'checks')
        body={'considered_source_ids':['a','b'],'relationships':[row()]}
        for receipt in [{'request_sha256':'other','result':raw(body)},
            {'request_sha256':req['id'],'result':raw(body)|{'status':'incomplete'}},
            {'request_sha256':req['id'],'result':raw(body|{'confidence':1})}]:
            self.assertFalse(self.v.assess(req,receipt)['contract_valid'])
        changed=copy.deepcopy(req);changed['targets']=['b']
        self.assertFalse(self.v.assess(changed,{'request_sha256':req['id'],'result':raw(body)})['contract_valid'])

    def test_baseline_uses_same_sources_and_literal_anchors(self):
        req=self.v.build_request(case(),['a'],'baseline')
        body={'considered_source_ids':['a','b'],'relationships':[{'id':'a','relationship':'supports',
            'explanation':'Direct assertion.','quotes':row()['quotes']}]}
        self.assertTrue(self.v.assess(req,{'request_sha256':req['id'],'result':raw(body)})['contract_valid'])
        body['relationships'][0]['quotes'][0]['text']='Invented quote.'
        self.assertFalse(self.v.assess(req,{'request_sha256':req['id'],'result':raw(body)})['contract_valid'])


if __name__=='__main__':unittest.main()
