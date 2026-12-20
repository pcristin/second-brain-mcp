import copy
import importlib
import unittest
from test_split_verification import document
from second_brain_mcp.project_catalog import canonical_json, sha256


class SourceRelationshipAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.m=importlib.import_module('scripts.analyze_source_relationships')
        self.p={'documents':[document('wiki/a.md','A retains one archive.'),document('wiki/b.md','B has a blue logo.')],
            'cases':[{'id':'S01'},{'id':'S02'}],
            'allowed_contexts':{c:{p:['wiki/a.md','wiki/b.md'] for p in ['wiki/a.md','wiki/b.md']} for c in ['S01','S02']}}
        self.p['packet_sha256']=sha256(canonical_json(self.p).encode())
        self.a={'reviewer_id':'a','packet_sha256':self.p['packet_sha256'],
            'reviewed_paths':['wiki/a.md','wiki/b.md'],
            'documents':[{'path':d['path'],'quote':d['text'],'labels':{c:['silent','na','na','clear'] for c in ['S01','S02']},'rationale':'The target does not discuss this proposition.','evidence':[]} for d in self.p['documents']]}
        self.b=copy.deepcopy(self.a);self.b['reviewer_id']='b'

    def test_all_pairs_required_and_exact_quotes_bound(self):
        self.assertEqual(len(self.m.labels(self.p,[self.a,self.b])),4)
        for mutation in ['missing_doc','missing_case','wrong_quote','same_reviewer','wrong_packet']:
            reviewers=copy.deepcopy([self.a,self.b])
            if mutation=='missing_doc':reviewers[1]['documents'].pop()
            elif mutation=='missing_case':del reviewers[1]['documents'][0]['labels']['S01']
            elif mutation=='wrong_quote':reviewers[1]['documents'][0]['quote']='Invented quote.'
            elif mutation=='same_reviewer':reviewers[1]['reviewer_id']='a'
            else:reviewers[1]['packet_sha256']='bad'
            with self.subTest(mutation=mutation),self.assertRaises(ValueError):self.m.labels(self.p,reviewers)

    def test_material_labels_need_exact_in_context_evidence(self):
        row=self.a['documents'][0];row['labels']['S01']=['opposes','same','inactive','clear']
        with self.assertRaises(ValueError):self.m.labels(self.p,[self.a,self.b])
        row['evidence']=[{'case_id':'S01','path':'wiki/a.md','quote':'retains one archive'}]
        values=self.m.labels(self.p,[self.a,self.b])
        self.assertIsNone(values['S01','wiki/a.md']['consensus'][0])
        self.assertEqual(values['S01','wiki/a.md']['consensus'][3],'clear')
        row['evidence'][0]['quote']='Invented quote'
        with self.assertRaises(ValueError):self.m.labels(self.p,[self.a,self.b])

    def test_forbidden_context_rejected_even_if_quote_exists_in_corpus(self):
        self.p['allowed_contexts']['S01']['wiki/a.md']=['wiki/a.md']
        self.p['packet_sha256']=sha256(canonical_json({k:v for k,v in self.p.items() if k!='packet_sha256'}).encode())
        for r in [self.a,self.b]:r['packet_sha256']=self.p['packet_sha256']
        row=self.a['documents'][0];row['labels']['S01']=['ambiguous','unknown','unknown','unresolved']
        row['evidence']=[{'case_id':'S01','path':'wiki/b.md','quote':'blue logo'}]
        with self.assertRaises(ValueError):self.m.labels(self.p,[self.a,self.b])

    def test_packet_edit_and_invalid_codes_rejected(self):
        self.a['documents'][0]['labels']['S01'][0]='supported'
        with self.assertRaises(ValueError):self.m.labels(self.p,[self.a,self.b])
        self.p['documents'][0]['text']='Edited body'
        with self.assertRaises(ValueError):self.m.labels(self.p,[self.b,self.b])

    def test_scores_and_choice_accuracy_are_separate_and_missing_is_not_correct(self):
        rows=[{'expected':'compatible','actual':{'judgment':'compatible','confidence':.94,'selected_probability':.99}},
              {'expected':'disagrees','actual':{'judgment':'compatible','confidence':.99,'selected_probability':.99}},
              {'expected':'compatible','actual':None}, {'expected':None,'actual':None}]
        result=self.m.score(rows)
        self.assertEqual(result['agreed_labels'],3)
        self.assertEqual(result['valid_results'],2)
        self.assertEqual(result['correct_below_gate'],1)
        self.assertEqual(result['wrong_above_gate'],1)
        self.assertEqual(result['missing_or_invalid'],1)
        self.assertEqual(result['label_disagreements'],1)

    def test_polarity_match_preserves_citations_query_and_all_context(self):
        a={'state':{'claims':[{'text':'Yes','citation_paths':['wiki/a.md']}],'sources':[{'path':'wiki/a.md','text':'whole body'}],'query':'same'},'questions':{'relation':{'type':'choice'}}}
        b=copy.deepcopy(a);b['state']['claims'][0]['text']='No'
        self.assertTrue(self.m.only_claim_text_differs(a,b))
        for key in ['query','sources','citations']:
            b=copy.deepcopy(a);b['state']['claims'][0]['text']='No'
            if key=='query':b['state']['query']='different'
            elif key=='sources':b['state']['sources'][0]['text']='truncated'
            else:b['state']['claims'][0]['citation_paths']=['wiki/b.md']
            self.assertFalse(self.m.only_claim_text_differs(a,b))

    def fixture(self):
        from second_brain_mcp.temporal_counterevidence import build_plan as v2
        from second_brain_mcp.scope_temporal import build_plan as v3
        from test_split_verification import replies
        self.p.update(as_of='2026-10-19T12:00:00Z',source_packet_sha256='frozen-origin')
        manifest={'packet_sha256':'frozen-origin','as_of':self.p['as_of'],'cases':[]}; receipts={}
        for case in self.p['cases']:
            case.update(query='Other query' if getattr(self,'different_query',False) and case['id']=='S02' else 'Retention',claim={'text':'A keeps one' if case['id'] in {'S01','S03'} else 'A keeps thirty','citation_paths':['wiki/a.md']})
            args=dict(documents=self.p['documents'],claim=case['claim'],query=case['query'],as_of=self.p['as_of'],model='jev-1.13.0')
            plans={'temporal_v2':v2(**args),'scope_time_v3':v3(**args)}
            manifest['cases'].append({'id':case['id'],'plans':plans})
            self.p['allowed_contexts'][case['id']]['wiki/a.md']=['wiki/a.md']
            for arm,plan in plans.items():
                generated=replies(plan)
                if arm=='scope_time_v3':
                    answers=generated[plan['tasks'][1]['id']]['result']['answers']
                    for key,choice in [('relation','compatible'),('scope','uncertain'),('temporal','uncertain')]:
                        answers[key].update(choice=choice,confidence=.94 if key=='relation' else .99,
                            probabilities={c:float(c==choice) for c in answers[key]['probabilities']})
                receipts.update(generated)
        self.p['packet_sha256']=sha256(canonical_json({k:v for k,v in self.p.items() if k!='packet_sha256'}).encode())
        for r in [self.a,self.b]:r['packet_sha256']=self.p['packet_sha256']
        return manifest,receipts

    def test_full_receipt_replay_and_missing_source_never_disappears(self):
        manifest,receipts=self.fixture();before=copy.deepcopy(receipts)
        result=self.m.analyze(self.p,manifest,[self.a,self.b],receipts)
        self.assertEqual(result['label_agreement']['pairs'],4)
        self.assertTrue(all(r['coverage']['complete'] for r in result['coverage']))
        self.assertEqual(result['metrics']['all']['scope_time_v3']['correct_below_gate'],2)
        self.assertEqual(result['polarity_pairs'][0]['exact_pairs'][0]['exact_except_claim_text'],True)
        self.assertEqual(receipts,before)
        del receipts[manifest['cases'][0]['plans']['scope_time_v3']['tasks'][1]['id']]
        result=self.m.analyze(self.p,manifest,[self.a,self.b],receipts)
        self.assertEqual(len(result['rows']),4)
        self.assertEqual(result['metrics']['all']['scope_time_v3']['missing_or_invalid'],1)
        self.assertFalse(next(r for r in result['coverage'] if r['case_id']=='S01' and r['arm']=='scope_time_v3')['coverage']['complete'])

    def test_changed_body_context_and_misbound_receipt_cannot_score(self):
        manifest,receipts=self.fixture()
        task=manifest['cases'][0]['plans']['scope_time_v3']['tasks'][1]
        receipts[task['id']]['request_sha256']='wrong'
        result=self.m.analyze(self.p,manifest,[self.a,self.b],receipts)
        self.assertEqual(result['metrics']['S01']['scope_time_v3']['missing_or_invalid'],1)
        self.p['allowed_contexts']['S01']['wiki/b.md']=['wiki/b.md']
        with self.assertRaises(ValueError):self.m.validate_context(self.p,manifest)

    def test_changed_query_is_separated_from_exact_claim_text_comparisons(self):
        self.different_query=True
        manifest,receipts=self.fixture()
        result=self.m.analyze(self.p,manifest,[self.a,self.b],receipts)
        pair=result['polarity_pairs'][0]
        self.assertEqual(pair['exact_pairs'],[])
        self.assertEqual(len(pair['confounded_pairs']),1)

    def test_confident_wrong_v2_conflict_is_not_a_clearance_regression(self):
        manifest,receipts=self.fixture()
        task=manifest['cases'][0]['plans']['temporal_v2']['tasks'][1]
        answer=receipts[task['id']]['result']['answers']['counter_0']
        answer.update(choice='conflict',confidence=.99,probabilities={'clear':0.,'conflict':1.,'unresolved':0.})
        result=self.m.analyze(self.p,manifest,[self.a,self.b],receipts)
        row=next(r for r in result['matched_clear_pairs'] if r['case_id']=='S01')
        self.assertFalse(row['correct_clear_became_low_confidence'])
