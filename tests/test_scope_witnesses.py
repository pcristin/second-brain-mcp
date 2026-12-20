import copy
import unittest
from second_brain_mcp import scope_witnesses as w

LEFT='Orchid Library lends six books per adult member.'
RIGHT='Orchid Library lends eight books per adult member.'


def proposal():
    def side(text):
        return {axis:{'status':'stated','value':value,'quotes':[text]} for axis,value in {
            'subject':'Orchid Library','property':'number of books lent',
            'setting':'library lending','qualification':'per adult member',
            'modality':'reported practice'}.items()}
    return {'left':side(LEFT),'right':side(RIGHT)}


def receipts(plan, *, relation='overlap'):
    result={}
    for task in plan['tasks']:
        answers={}
        for key,q in task['questions'].items():
            choice=relation if task['phase']=='comparison' else ('complete' if key.endswith('_complete') else 'grounded')
            answers[key]={'type':'choice','choice':choice,'confidence':.99,
                          'probabilities':{k:1.0 if k==choice else 0.0 for k in q['criteria']}}
        result[task['id']]={'request_sha256':task['id'],'result':{
            'model':plan['model'],'answers':answers,'usage':{'input_tokens':10}}}
    return result


class ScopeWitnessTests(unittest.TestCase):
    def plan(self):return w.build_plan(LEFT,RIGHT,proposal(),model='jev-1.13.0')

    def test_only_verified_bindings_establish_scope_overlap_not_claim_truth(self):
        p=self.plan();r=w.summarize(p,receipts(p))
        self.assertEqual(r['judgment'],'overlap');self.assertTrue(r['complete'])
        self.assertFalse(r['production_eligible']);self.assertNotIn('claim_usable',r)
        self.assertEqual(p['inputs'],{'left':LEFT,'right':RIGHT})

    def test_unanchored_and_ambiguous_quotes_rejected(self):
        p=proposal();p['left']['subject']['quotes']=['Missing text']
        with self.assertRaises(ValueError):w.build_plan(LEFT,RIGHT,p,model='jev-1.13.0')
        p=proposal();p['left']['subject']['quotes']=['Orchid Library']
        with self.assertRaises(ValueError):w.build_plan(LEFT+' '+LEFT,RIGHT,p,model='jev-1.13.0')

    def test_omitted_scope_axes_and_unqualified_entities_rejected(self):
        p=proposal();del p['left']['qualification']
        with self.assertRaises(ValueError):w.build_plan(LEFT,RIGHT,p,model='jev-1.13.0')
        p=proposal();p['left']['subject']={'status':'unqualified','value':'all','quotes':[]}
        with self.assertRaises(ValueError):w.build_plan(LEFT,RIGHT,p,model='jev-1.13.0')

    def test_valid_exclusion_requires_grounded_operands(self):
        p=self.plan();rs=receipts(p);comparison=p['tasks'][1]
        a=rs[comparison['id']]['result']['answers']['setting']
        a['choice']='excluded';a['probabilities']={'overlap':0,'excluded':1,'uncertain':0}
        joint=rs[comparison['id']]['result']['answers']['joint']
        joint['choice']='excluded';joint['probabilities']={'overlap':0,'excluded':1,'uncertain':0}
        self.assertEqual(w.summarize(p,rs)['judgment'],'excluded')
        rs[p['tasks'][0]['id']]['result']['answers']['right_setting']['confidence']=.94
        self.assertEqual(w.summarize(p,rs)['judgment'],'unresolved')

    def test_either_raw_gate_or_incomplete_binding_coverage_blocks(self):
        p=self.plan();rs=receipts(p);a=rs[p['tasks'][1]['id']]['result']['answers']['property']
        a['probabilities']={'overlap':.94,'excluded':.03,'uncertain':.03}
        self.assertEqual(w.summarize(p,rs)['judgment'],'unresolved')
        rs=receipts(p);a=rs[p['tasks'][0]['id']]['result']['answers']['left_complete']
        a['choice']='incomplete';a['probabilities']={'complete':0,'incomplete':1,'uncertain':0}
        self.assertEqual(w.summarize(p,rs)['judgment'],'unresolved')

    def test_ambiguous_bindings_cannot_be_promoted_by_comparison(self):
        p=proposal();p['left']['setting']={'status':'ambiguous','value':'Unspecified setting','quotes':[]}
        plan=w.build_plan(LEFT,RIGHT,p,model='jev-1.13.0')
        self.assertEqual(w.summarize(plan,receipts(plan))['judgment'],'unresolved')

    def test_missing_or_misbound_receipts_are_incomplete(self):
        p=self.plan();rs=receipts(p);rs.pop(p['tasks'][0]['id'])
        self.assertFalse(w.summarize(p,rs)['complete'])
        rs=receipts(p);rs[p['tasks'][0]['id']]['request_sha256']='wrong'
        self.assertFalse(w.summarize(p,rs)['complete'])

    def test_mutating_frozen_inputs_does_not_reuse_old_proof(self):
        p=self.plan();rs=receipts(p);p['inputs']['left']='Different statement'
        r=w.summarize(p,rs);self.assertFalse(r['complete']);self.assertEqual(r['judgment'],'unresolved')

    def test_axis_overlap_does_not_prove_joint_applicability(self):
        p=self.plan();rs=receipts(p)
        a=rs[p['tasks'][1]['id']]['result']['answers']['joint']
        a['choice']='uncertain';a['probabilities']={'overlap':0,'excluded':0,'uncertain':1}
        self.assertEqual(w.summarize(p,rs)['judgment'],'unresolved')

    def test_conflicting_axis_and_joint_proofs_cannot_clear_evidence(self):
        p=self.plan();rs=receipts(p)
        a=rs[p['tasks'][1]['id']]['result']['answers']['setting']
        a['choice']='excluded';a['probabilities']={'overlap':0,'excluded':1,'uncertain':0}
        self.assertEqual(w.summarize(p,rs)['judgment'],'unresolved')

    def test_joint_exclusion_can_explain_individually_overlapping_axes(self):
        p=self.plan();rs=receipts(p)
        a=rs[p['tasks'][1]['id']]['result']['answers']['joint']
        a['choice']='excluded';a['probabilities']={'overlap':0,'excluded':1,'uncertain':0}
        self.assertEqual(w.summarize(p,rs)['judgment'],'excluded')

if __name__=='__main__':unittest.main()
