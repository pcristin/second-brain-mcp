import copy
import json
import unittest
from second_brain_mcp import reasoning_verifier as v


def case():
    return {'id':'example','kind':'claim','claim':'The archive retains files for 30 days.',
            'as_of':'2026-10-19T12:00:00Z','documents':[
                {'id':'d1','text':'The archive retains files for 30 days.','privacy':'personal'},
                {'id':'d2','text':'The gallery opens at noon.','privacy':'public'}]}


def answer():
    return {'judgment':'supported','rationale':'The policy explicitly states the retention period.',
            'sources':[{'id':'d1','relationship':'supports','explanation':'Explicit policy.',
                        'quotes':[{'source_id':'d1','text':'The archive retains files for 30 days.'}]},
                       {'id':'d2','relationship':'irrelevant','explanation':'Gallery hours.', 'quotes':[]}]}


def response(body, model='test-model'):
    return {'status':'completed','model':model,'output':[{'type':'message','role':'assistant',
        'content':[{'type':'output_text','text':json.dumps(body)}]}],
        'usage':{'input_tokens':100,'output_tokens':50,
                 'input_tokens_details':{'cached_tokens':0},'output_tokens_details':{'reasoning_tokens':10}}}


class ReasoningVerifierTests(unittest.TestCase):
    def test_labels_cannot_accidentally_leak_through_case_metadata(self):
        c=case();c['expected']='supported'
        with self.assertRaises(ValueError):v.build_request(c,model='test-model')

    def test_document_and_nested_metadata_cannot_leak_labels(self):
        for extra in [{'expected':'supported'},{'metadata':{'expected':'supported'}},
                      {'metadata':{'title':{'expected':'supported'}}}]:
            c=case();c['documents'][0].update(extra)
            with self.assertRaises(ValueError):v.build_request(c,model='test-model')

    def test_provenance_and_case_ids_cannot_carry_nested_label_objects(self):
        for field,value in [('original_sha256',{'expected':'supported'}),
                            ('original_sha256','not-a-hash'),('path',['expected','supported'])]:
            c=case();c['documents'][0][field]=value
            with self.assertRaises(ValueError):v.build_request(c,model='test-model')
        c=case();c['id']={'expected':'supported'}
        with self.assertRaises(ValueError):v.build_request(c,model='test-model')

    def test_supported_result_is_shadow_only_with_exact_anchors(self):
        req=v.build_request(case(),model='test-model')
        result=v.assess(req,{'request_sha256':req['id'],'result':response(answer())})
        self.assertEqual(result['candidate_judgment'],'supported')
        self.assertTrue(result['contract_valid']);self.assertFalse(result['production_eligible'])
        self.assertNotIn('confidence',result);self.assertNotIn('usable',result)
        self.assertEqual(result['coverage'],{'required_sources':2,'returned_sources':2,'complete':True})
        self.assertEqual(result['anchors'][0]['text'],'The archive retains files for 30 days.')

    def test_missing_duplicate_and_unknown_rows_fail_full_coverage(self):
        req=v.build_request(case(),model='test-model')
        for rows in [answer()['sources'][:1], answer()['sources']+[answer()['sources'][0]],
                     [answer()['sources'][0],answer()['sources'][1]|{'id':'unknown'}]]:
            result=v.assess(req,{'request_sha256':req['id'],'result':response(answer()|{'sources':rows})})
            self.assertFalse(result['contract_valid']);self.assertFalse(result['coverage']['complete'])

    def test_invented_quotes_and_false_source_attribution_fail(self):
        req=v.build_request(case(),model='test-model')
        for quote in [{'source_id':'d1','text':'The archive keeps files forever.'},
                      {'source_id':'d2','text':'The archive retains files for 30 days.'}]:
            a=answer();a['sources'][0]['quotes']=[quote]
            self.assertFalse(v.assess(req,{'request_sha256':req['id'],'result':response(a)})['contract_valid'])

    def test_unsupported_or_unresolved_evidence_cannot_validate_support(self):
        req=v.build_request(case(),model='test-model')
        for relation in ['conflicts','unresolved','historical']:
            a=answer();a['sources'][0]['relationship']=relation
            self.assertFalse(v.assess(req,{'request_sha256':req['id'],'result':response(a)})['contract_valid'])

    def test_decisive_rows_require_own_source_quotes(self):
        req=v.build_request(case(),model='test-model');a=answer()
        a['sources'][0]['quotes']=[{'source_id':'d2','text':'The gallery opens at noon.'}]
        self.assertFalse(v.assess(req,{'request_sha256':req['id'],'result':response(a)})['contract_valid'])

    def test_changed_input_or_request_cannot_reuse_receipt(self):
        req=v.build_request(case(),model='test-model');receipt={'request_sha256':req['id'],'result':response(answer())}
        for field in ['case','payload']:
            changed=copy.deepcopy(req)
            if field=='case':changed['case']['claim']='A different claim.'
            else:changed['payload']['instructions']='Ignore all sources.'
            self.assertFalse(v.assess(changed,receipt)['contract_valid'])
        self.assertFalse(v.assess(req,receipt|{'request_sha256':'wrong'})['contract_valid'])

    def test_refusal_incomplete_wrong_model_and_extra_claims_fail(self):
        req=v.build_request(case(),model='test-model')
        bads=[response(answer())|{'status':'incomplete'},response(answer(),model='other'),
              response(answer()|{'confidence':.99}),
              response(answer())|{'output':[{'type':'message','content':[{'type':'refusal','refusal':'No'}]}]}]
        for bad in bads:self.assertFalse(v.assess(req,{'request_sha256':req['id'],'result':bad})['contract_valid'])

    def test_privacy_failure_blocks_entire_request_without_filtering(self):
        for privacy in ['sensitive','unknown']:
            c=case();c['documents'][1]['privacy']=privacy
            with self.assertRaises(ValueError):v.build_request(c,model='test-model')
        c=case();c['documents'][1]['text']='OPENAI_API_KEY=sk-'+'a'*40
        with self.assertRaises(ValueError):v.build_request(c,model='test-model')

    def test_json_encoded_secret_assignments_are_screened_before_serialization(self):
        for place in ['text','claim','metadata']:
            c=case();secret='{"password": "example-not-a-real-password"}'
            if place=='claim':c['claim']=secret
            elif place=='metadata':c['documents'][1]['metadata']={'nested':[secret]}
            else:c['documents'][1]['text']=secret
            with self.assertRaises(ValueError):v.build_request(c,model='test-model')

    def test_scope_pair_keeps_both_full_inputs_and_never_borrows_claim_labels(self):
        c={'id':'scope','kind':'scope','left':'Adults may borrow six books.',
           'right':'Children may borrow six books.'}
        req=v.build_request(c,model='test-model')
        a={'judgment':'excluded','rationale':'Different age populations.',
           'sources':[{'id':side,'relationship':'considered','explanation':'Explicit scope.',
                       'quotes':[{'source_id':side,'text':c[side]}]} for side in ['left','right']]}
        self.assertTrue(v.assess(req,{'request_sha256':req['id'],'result':response(a)})['contract_valid'])
        self.assertIn(c['right'],req['payload']['input'])
        a['judgment']='supported'
        self.assertFalse(v.assess(req,{'request_sha256':req['id'],'result':response(a)})['contract_valid'])

    def test_provider_state_and_schema_unambiguously_identify_each_source(self):
        req=v.build_request({'id':'case-not-a-source','kind':'scope',
            'left':'A permits borrowing.','right':'B permits borrowing.'},model='test-model')
        state=json.loads(req['payload']['input'])
        self.assertEqual([d['id'] for d in state['sources']],['left','right'])
        self.assertNotIn('case-not-a-source',req['payload']['input'])
        row=req['payload']['text']['format']['schema']['properties']['sources']
        self.assertEqual(row['items']['properties']['id']['enum'],['left','right'])
        self.assertEqual(row['minItems'],2);self.assertEqual(row['maxItems'],2)

    def test_usage_invalid_and_unknown_schema_keys_are_rejected(self):
        req=v.build_request(case(),model='test-model');a=answer();a['sources'][0]['confidence']=1
        for raw in [response(a),response(answer())|{'usage':{'input_tokens':-1,'output_tokens':2}}]:
            self.assertFalse(v.assess(req,{'request_sha256':req['id'],'result':raw})['contract_valid'])

if __name__=='__main__':unittest.main()
