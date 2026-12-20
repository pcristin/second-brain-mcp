import copy
import importlib
import unittest
from test_split_verification import document
from second_brain_mcp.project_catalog import canonical_json, sha256
from second_brain_mcp.split_verification import build_plan as split
from second_brain_mcp.temporal_counterevidence import build_plan as temporal
from scripts.eval_split_verification import implementation_hashes


class NaturalEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.module = importlib.import_module('scripts.eval_natural_counterevidence')
        self.packet = {'as_of': '2026-10-19T12:00:00Z', 'limitations': [],
            'documents': [document('wiki/a.md', 'Policy: retain one archive.'),
                          document('wiki/b.md', 'Earlier policy: retain thirty archives.')],
            'cases': [{'id':'R01','query':'What is the retention policy?',
                       'claim':{'text':'Retain one archive.','citation_paths':['wiki/a.md']}}]}
        self.packet['packet_sha256'] = sha256(canonical_json(self.packet).encode())
        args = dict(documents=self.packet['documents'],claim=self.packet['cases'][0]['claim'],
                    query=self.packet['cases'][0]['query'],as_of=self.packet['as_of'],model='jev-1.13.0')
        self.pre = {'packet_sha256':self.packet['packet_sha256'],
            'implementation_hashes':implementation_hashes(),
            'plans':{'R01':{'split_v1':split(**args),'temporal_v2':temporal(**args)}}}
        self.labels = [{'reviewer_id':who,'packet_sha256':self.packet['packet_sha256'],
            'reviewed_paths':['wiki/a.md','wiki/b.md'],
            'cases':[{'id':'R01','label':'supported','rationale':'The cited policy states one archive.',
                      'evidence_paths':['wiki/a.md'],'unresolved':[]}]} for who in ['a','b']]

    def freeze(self):
        return self.module.freeze(self.packet,self.pre,self.labels)

    def test_full_agreement_preserves_full_corpus_and_labels_stay_out_of_requests(self):
        frozen=self.freeze()
        self.assertTrue(frozen['cases'][0]['expected'])
        for plan in frozen['cases'][0]['plans'].values():
            self.assertEqual(set(plan['hashes']),{'wiki/a.md','wiki/b.md'})
            for task in plan['tasks']:
                self.assertNotIn('label',task['state'])
                self.assertNotIn('rationale',task['state'])
        self.assertEqual(frozen['label_summary']['agreed'],1)

    def test_disagreements_have_no_ground_truth_label(self):
        self.labels[1]['cases'][0]['label']='insufficient'
        frozen=self.freeze()
        self.assertIsNone(frozen['cases'][0]['expected'])
        self.assertEqual(frozen['label_summary']['disagreements'],['R01'])

    def test_two_negative_labels_that_differ_are_still_disagreements(self):
        self.labels[0]['cases'][0]['label']='contradicted'
        self.labels[1]['cases'][0]['label']='insufficient'
        self.assertIsNone(self.freeze()['cases'][0]['expected'])

    def test_agreed_insufficient_requires_abstention(self):
        for label in self.labels: label['cases'][0]['label']='insufficient'
        self.assertFalse(self.freeze()['cases'][0]['expected'])

    def test_both_distinct_reviewers_and_all_documents_required(self):
        for change in ['missing_reviewer','same_identity','missing_path','duplicate_path','missing_case','invalid_label','bad_citation']:
            with self.subTest(change=change):
                labels=copy.deepcopy(self.labels)
                if change=='missing_reviewer':labels.pop()
                elif change=='same_identity':labels[1]['reviewer_id']='a'
                elif change=='missing_path':labels[1]['reviewed_paths'].pop()
                elif change=='duplicate_path':labels[1]['reviewed_paths'].append('wiki/a.md')
                elif change=='missing_case':labels[1]['cases']=[]
                elif change=='invalid_label':labels[1]['cases'][0]['label']=True
                else:labels[1]['cases'][0]['evidence_paths']=['wiki/missing.md']
                with self.assertRaises(ValueError):self.module.freeze(self.packet,self.pre,labels)

    def test_packet_edits_and_misbound_labels_are_rejected(self):
        self.packet['documents'][0]['text']='Edited after labeling.'
        with self.assertRaises(ValueError):self.freeze()
        self.packet['documents'][0]['text']='Policy: retain one archive.'
        self.labels[0]['packet_sha256']='wrong'
        with self.assertRaises(ValueError):self.freeze()

    def test_candidate_or_frozen_plan_edits_require_new_protocol(self):
        self.pre['implementation_hashes']['second_brain_mcp/temporal_counterevidence.py']='changed'
        with self.assertRaises(ValueError):self.freeze()
        self.pre['implementation_hashes']=implementation_hashes()
        self.pre['plans']['R01']['temporal_v2']['tasks'].pop()
        with self.assertRaises(ValueError):self.freeze()

    def test_historical_provenance_changes_manifest_even_when_plans_match(self):
        self.pre['source_manifest_sha256']='a'*64
        first=self.freeze()
        self.pre['source_manifest_sha256']='b'*64
        changed=self.freeze()
        self.assertNotEqual(first,changed)
        self.assertEqual(changed['prelabel_sha256'],sha256(canonical_json(self.pre).encode()))
