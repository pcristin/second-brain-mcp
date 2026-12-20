"""Behavioral safety checks for evaluation-only attribute-local uncertainty."""
import copy
from importlib.util import find_spec
import json
import unittest
from test_source_relationships import raw


def case():
    return {'id':'example','kind':'claim','claim':'Policy requires encryption and monthly audits.',
            'as_of':'2026-10-20T10:00:00Z','documents':[
                {'id':'a','text':'Policy requires encryption. Runtime encryption is unknown.','privacy':'public'},
                {'id':'b','text':'Policy requires monthly audits.','privacy':'public'}]}


def link(part, relation, quote, *, uncertainties=None):
    return {'part_id':part,'relationship':relation,'attributes':['modality'],
            'explanation':'The quoted statement concerns the stated policy obligation.',
            'quotes':[quote],'uncertainties':uncertainties or []}


def body():
    qa={'source_id':'a','text':'Policy requires encryption.'}
    qb={'source_id':'b','text':'Policy requires monthly audits.'}
    return {'claim_fidelity':'faithful','claim_explanation':'Both required policy obligations retained.',
        'parts':[
            {'id':'p1','claim_span':'Policy requires encryption',
             'assertion':'Policy requires encryption.','attribute':'encryption requirement'},
            {'id':'p2','claim_span':' and monthly audits.',
             'assertion':'Policy requires monthly audits.','attribute':'audit frequency requirement'}],
        'considered_source_ids':['a','b'],
        'sources':[
            {'id':'a','links':[link('p1','supports',qa),link('p2','context',qa)]},
            {'id':'b','links':[link('p1','context',qb),link('p2','supports',qb)]}]}


class AttributeTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec('second_brain_mcp.claim_attributes'),
                             'attribute-local verifier is missing')
        from second_brain_mcp import claim_attributes
        self.v=claim_attributes

    def assess(self, value=None):
        req=self.v.build_request(case(),'attributes')
        return self.v.assess(req,{'request_sha256':req['id'],'result':raw(value or body())})

    def test_joint_sources_support_all_required_parts(self):
        result=self.assess()
        self.assertTrue(result['contract_valid'])
        self.assertEqual(result['judgment'],'supported')
        self.assertFalse(result['production_eligible'])
        self.assertEqual(result['coverage']['source_part_pairs'],4)

    def test_nonmaterial_runtime_uncertainty_does_not_veto_policy(self):
        value=body()
        value['sources'][0]['links'][0]['uncertainties']=[{
            'attribute':'modality','issue':'Actual runtime encryption is unknown.',
            'bearing':'nonmaterial','explanation':'Runtime observation does not change the policy requirement.',
            'quotes':[{'source_id':'a','text':'Runtime encryption is unknown.'}]}]
        self.assertEqual(self.assess(value)['judgment'],'supported')
        for bearing in ['material','unknown']:
            value['sources'][0]['links'][0]['uncertainties'][0]['bearing']=bearing
            result=self.assess(value)
            self.assertEqual(result['judgment'],'insufficient')
            self.assertEqual(result['parts'][0]['judgment'],'insufficient')
            self.assertEqual(result['parts'][1]['judgment'],'supported')

    def test_missing_support_for_one_part_never_approves_conjunction(self):
        value=body();value['sources'][1]['links'][1]['relationship']='context'
        self.assertEqual(self.assess(value)['judgment'],'insufficient')

    def test_conflict_is_local_but_refutes_whole_conjunction(self):
        value=body();value['sources'][1]['links'][1]['relationship']='conflicts'
        result=self.assess(value)
        self.assertEqual(result['judgment'],'contradicted')
        self.assertEqual([p['judgment'] for p in result['parts']],['supported','contradicted'])

    def test_every_source_part_pair_required_including_background(self):
        for mutate in [
            lambda b:b['sources'].pop(),
            lambda b:b['sources'][0]['links'].pop(),
            lambda b:b['sources'][0]['links'].append(b['sources'][0]['links'][0]),
            lambda b:b['considered_source_ids'].__setitem__(1,'a')]:
            value=body();mutate(value)
            self.assertFalse(self.assess(value)['contract_valid'])

    def test_claim_partition_cannot_drop_or_rewrite_a_qualification(self):
        value=body();value['parts'][1]['claim_span']=' and audits.'
        self.assertFalse(self.assess(value)['contract_valid'])
        value=body();value['claim_fidelity']='uncertain'
        self.assertEqual(self.assess(value)['judgment'],'insufficient')

    def test_unanchored_nonmateriality_and_unknown_fields_rejected(self):
        value=body()
        value['sources'][0]['links'][0]['uncertainties']=[{
            'attribute':'time','issue':'Unknown date.','bearing':'nonmaterial',
            'explanation':'Unrelated date.','quotes':[]}]
        self.assertFalse(self.assess(value)['contract_valid'])
        value=body();value['sources'][0]['links'][0]['confidence']=1
        self.assertFalse(self.assess(value)['contract_valid'])

    def test_unresolved_link_requires_explicit_uncertainty(self):
        value=body();value['sources'][0]['links'][0]['relationship']='unresolved'
        self.assertFalse(self.assess(value)['contract_valid'])

    def test_full_documents_in_both_arms_and_changes_bind_identity(self):
        for arm in ['baseline','attributes']:
            req=self.v.build_request(case(),arm)
            self.assertEqual(json.loads(req['payload']['input'])['sources'],case()['documents'])
            changed=case();changed['documents'][1]['text']+=' Extra detail.'
            self.assertNotEqual(req['id'],self.v.build_request(changed,arm)['id'])
        req=self.v.build_request(case(),'attributes');req['case']['claim']='Changed claim'
        self.assertFalse(self.v.assess(req,{'request_sha256':req['id'],'result':raw(body())})['contract_valid'])

    def test_baseline_keeps_global_unknown_and_exact_inventory(self):
        req=self.v.build_request(case(),'baseline')
        value={'considered_source_ids':['a','b'],'relationships':[
            {'id':'a','relationship':'supports','explanation':'Stated policy.',
             'quotes':[{'source_id':'a','text':'Policy requires encryption.'}]},
            {'id':'b','relationship':'unresolved','explanation':'Unknown applicability.',
             'quotes':[{'source_id':'b','text':'Policy requires monthly audits.'}]}]}
        result=self.v.assess(req,{'request_sha256':req['id'],'result':raw(value)})
        self.assertTrue(result['contract_valid'])
        self.assertEqual(result['judgment'],'insufficient')


if __name__=='__main__':unittest.main()
