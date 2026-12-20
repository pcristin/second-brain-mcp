import copy
import tempfile
import unittest
from pathlib import Path
import test_source_relationship_analysis as fixtures


class SourceRelationshipProbeTests(unittest.TestCase):
    def fixture(self):
        base=fixtures.SourceRelationshipAnalysisTests();base.setUp()
        for case,new in zip(base.p['cases'],['S03','S04']):
            old=case['id'];case['id']=new
            base.p['allowed_contexts'][new]=base.p['allowed_contexts'].pop(old)
            for review in [base.a,base.b]:
                for row in review['documents']:row['labels'][new]=row['labels'].pop(old)
        manifest,receipts=base.fixture()
        analysis=base.m.analyze(base.p,manifest,[base.a,base.b],receipts)
        return analysis,manifest

    def test_freeze_preserves_full_state_and_changes_only_question_grouping(self):
        from scripts.probe_source_relationships import freeze
        analysis,manifest=self.fixture();before=copy.deepcopy(manifest)
        frozen=freeze(analysis,manifest,count=1)
        self.assertEqual(manifest,before)
        self.assertFalse(frozen['production_eligible'])
        self.assertEqual(len(frozen['requests']),4)
        tasks={t['id']:t for c in manifest['cases'] for t in c['plans']['scope_time_v3']['tasks']}
        for request in frozen['requests']:
            original=tasks[request['original_id']]
            self.assertEqual(request['state'],original['state'])
            expected=original['questions'] if request['arm']=='exact_repeat' else {'relation':original['questions']['relation']}
            self.assertEqual(request['questions'],expected)

    def test_changed_manifest_or_nonexact_pair_is_rejected(self):
        from scripts.probe_source_relationships import freeze
        analysis,manifest=self.fixture()
        altered=copy.deepcopy(manifest);altered['as_of']='changed'
        with self.assertRaises(ValueError):freeze(analysis,altered,count=1)
        analysis['polarity_pairs'][1]['exact_pairs']=[]
        with self.assertRaises(ValueError):freeze(analysis,manifest,count=1)

    def test_selection_does_not_depend_on_confidence_and_replay_never_retries(self):
        from scripts.probe_source_relationships import freeze, run
        analysis,manifest=self.fixture();a=freeze(analysis,manifest,count=1)
        for row in analysis['polarity_pairs'][1]['exact_pairs']:row['confidence_first']=0.;row['confidence_second']=1.
        b=freeze(analysis,manifest,count=1)
        self.assertEqual(a['selected_paths'],b['selected_paths'])
        calls=[]
        def failed(request):
            calls.append(request['id']);return {'request_sha256':request['id'],'failure':'provider_failure'}
        with tempfile.TemporaryDirectory() as directory:
            first=run(a,Path(directory),failed)
            second=run(a,Path(directory),failed)
        self.assertEqual(len(calls),4)
        self.assertEqual(first,second)
        self.assertEqual(first['totals']['missing_or_invalid'],4)
        self.assertFalse(first['production_eligible'])

    def test_missing_secondary_answer_invalidates_exact_repeat(self):
        from scripts.probe_source_relationships import freeze, run
        analysis,manifest=self.fixture();frozen=freeze(analysis,manifest,count=1)
        from test_split_verification import replies
        def incomplete(request):
            plan={'model':request['model'],'tasks':[request]}
            receipt=replies(plan)[request['id']]
            receipt['result']['answers']={k:v for k,v in receipt['result']['answers'].items() if k=='relation'}
            receipt['result']['answers']['relation'].update(choice='compatible',probabilities={'compatible':1.,'disagrees':0.,'uncertain':0.})
            return receipt
        with tempfile.TemporaryDirectory() as directory:
            report=run(frozen,Path(directory),incomplete)
        self.assertEqual(report['totals']['missing_or_invalid'],2)
