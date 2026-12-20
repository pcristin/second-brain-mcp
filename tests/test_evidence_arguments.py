from importlib.util import find_spec
import json
import unittest
from test_claim_attributes import case,body
from test_source_relationships import raw


def argument(part, quote, support='none', challenge='none', counterclaim='', **extra):
    return {'part_id':part,'support':support,'challenge':challenge,'counterclaim':counterclaim,
            'support_gaps':[],'challenge_gaps':[],'background':'context',
            'attributes':['modality'],'explanation':'Evidence for this assertion.',
            'quotes':[quote],**extra}


def arguments():
    b=body()
    for source in b['sources']:
        source['links']=[argument(l['part_id'],l['quotes'][0],
            support='established' if l['relationship']=='supports' else 'none') for l in source['links']]
    return b


class ArgumentTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec('second_brain_mcp.evidence_arguments'),'argument evaluator missing')
        from second_brain_mcp import evidence_arguments
        self.v=evidence_arguments

    def assess(self,b=None,arm='arguments_quotes'):
        req=self.v.build_request(case(),arm)
        return self.v.assess(req,{'request_sha256':req['id'],'result':raw(b or arguments())})

    def gap(self):
        return {'attribute':'quantifier','explanation':'This source does not establish the general rule.',
                'quotes':[{'source_id':'a','text':'Runtime encryption is unknown.'}]}

    def test_incomplete_source_does_not_veto_independent_support(self):
        b=arguments()
        b['sources'][0]['links'][1]['support']='incomplete'
        b['sources'][0]['links'][1]['support_gaps']=[self.gap()]
        result=self.assess(b)
        self.assertTrue(result['contract_valid'])
        self.assertEqual(result['judgment'],'supported')
        self.assertFalse(result['production_eligible'])

    def test_support_dependency_disables_its_own_support(self):
        b=arguments();b['sources'][0]['links'][0]['support_gaps']=[self.gap()]
        self.assertEqual(self.assess(b)['judgment'],'insufficient')

    def test_possible_counterclaim_blocks_despite_independent_support(self):
        for challenge in ['possible','unknown']:
            b=arguments();l=b['sources'][0]['links'][1]
            l.update(challenge=challenge,counterclaim='The audit requirement does not apply.',
                     challenge_gaps=[self.gap()])
            result=self.assess(b)
            self.assertEqual(result['judgment'],'insufficient')
            self.assertEqual(result['parts'][0]['judgment'],'supported')

    def test_established_counterclaim_refutes_but_unknown_dependency_prevents_refutation(self):
        b=arguments();l=b['sources'][0]['links'][1]
        l.update(challenge='conflict',counterclaim='Audits are not required.')
        self.assertEqual(self.assess(b)['judgment'],'contradicted')
        l['challenge_gaps']=[self.gap()]
        self.assertEqual(self.assess(b)['judgment'],'insufficient')

    def test_counterclaim_cannot_be_empty_or_hidden_under_none(self):
        for change in [{'challenge':'conflict'},{'challenge':'possible','challenge_gaps':[self.gap()]},
                       {'counterclaim':'Audits are forbidden.'},{'challenge_gaps':[self.gap()]}]:
            b=arguments();b['sources'][0]['links'][0].update(change)
            self.assertFalse(self.assess(b)['contract_valid'])

    def test_absence_of_support_cannot_become_support(self):
        b=arguments()
        for s in b['sources']:
            for l in s['links']:l['support']='none'
        self.assertEqual(self.assess(b)['judgment'],'insufficient')

    def test_all_four_arms_receive_identical_complete_segmented_sources(self):
        payloads=[self.v.build_request(case(),a)['payload'] for a in self.v.ARMS]
        self.assertEqual(len({p['input'] for p in payloads}),1)
        for key in ['model','reasoning','max_output_tokens']:
            self.assertTrue(all(p[key]==payloads[0][key] for p in payloads))
        sources=json.loads(payloads[0]['input'])['sources']
        self.assertEqual([''.join(s['text'] for s in d['segments']) for d in sources],
                         [d['text'] for d in case()['documents']])

    def test_every_source_and_part_is_required(self):
        for mutate in [lambda b:b['sources'].pop(),
                       lambda b:b['sources'][0]['links'].pop(),
                       lambda b:b['parts'][1].update(claim_span=' and audits.')]:
            b=arguments();mutate(b)
            self.assertFalse(self.assess(b)['contract_valid'])

    def test_materiality_control_retains_its_global_uncertainty_behavior(self):
        b=body()
        b['sources'][0]['links'][1]['uncertainties']=[{
            'attribute':'quantifier','issue':'Only partial support.','bearing':'material',
            'explanation':'Does not establish the whole rule.','quotes':[self.gap()['quotes'][0]]}]
        self.assertEqual(self.assess(b,'materiality_quotes')['judgment'],'insufficient')

    def test_reference_resolution_copies_source_text_without_case_repair(self):
        b=arguments()
        for s in b['sources']:
            for l in s['links']:
                l['quotes']=[{'source_id':s['id'],'span_id':f'{s["id"]}:0'}]
        r=self.assess(b,'arguments_spans')
        self.assertTrue(r['contract_valid'])
        self.assertEqual(r['sources'][0]['links'][0]['quotes'][0]['text'],case()['documents'][0]['text'])
        self.assertEqual(r['sources'][0]['links'][0]['anchors'][0]['start'],0)
        b['sources'][0]['links'][0]['quotes'][0]['source_id']='b'
        self.assertFalse(self.assess(b,'arguments_spans')['contract_valid'])

    def test_unknown_reference_and_changed_input_fail_closed(self):
        b=arguments()
        for source in b['sources']:
            for link in source['links']:
                link['quotes']=[{'source_id':source['id'],'span_id':source['id']+':0'}]
        self.assertTrue(self.assess(b,'arguments_spans')['contract_valid'])
        b['sources'][0]['links'][0]['quotes'][0]['span_id']='missing'
        self.assertFalse(self.assess(b,'arguments_spans')['contract_valid'])
        req=self.v.build_request(case(),'arguments_quotes');req['case']['documents'][0]['text']+=' Changed.'
        self.assertFalse(self.v.assess(req,{'request_sha256':req['id'],'result':raw(arguments())})['contract_valid'])

    def test_raw_quotations_still_reject_changed_case(self):
        b=arguments();b['sources'][0]['links'][0]['quotes'][0]['text']='policy requires encryption.'
        self.assertFalse(self.assess(b,'arguments_quotes')['contract_valid'])
        self.assertTrue(self.assess(arguments())['contract_valid'])

    def test_materiality_spans_resolve_nested_uncertainties(self):
        b=body()
        b['sources'][0]['links'][0]['uncertainties']=[{
            'attribute':'modality','issue':'Unknown runtime.','bearing':'nonmaterial',
            'explanation':'Requirement differs from runtime.',
            'quotes':[{'source_id':'a','span_id':'a:0'}]}]
        for source in b['sources']:
            for link in source['links']:
                link['quotes']=[{'source_id':source['id'],'span_id':source['id']+':0'}]
        result=self.assess(b,'materiality_spans')
        self.assertEqual(result['judgment'],'supported')
        self.assertEqual(len(result['sources'][0]['links'][0]['anchors']),2)

    def test_span_partition_preserves_unicode_whitespace_and_long_lines(self):
        c=case();c['documents'][0]['text']='Ладога\n\n'+('а'*1200)+'  \n'
        req=self.v.build_request(c,'arguments_spans')
        segments=json.loads(req['payload']['input'])['sources'][0]['segments']
        self.assertEqual(''.join(s['text'] for s in segments),c['documents'][0]['text'])
        self.assertGreater(len(segments),1)


if __name__=='__main__':unittest.main()
