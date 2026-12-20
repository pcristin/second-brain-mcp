"""Subject labels organize immutable originals without promoting their claims."""
from datetime import datetime, timezone, timedelta
from dataclasses import replace
import unittest
from unittest.mock import patch
import test_attributed_capture_store as support
from second_brain_mcp.capture_taxonomy import process_capture_taxonomy
from second_brain_mcp.memory_taxonomy import TAXONOMY_VERSION
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.typesafe_client import TypeSafeError

class Store:
    def __init__(self):
        self.validation={'taxonomy':{'valid':True,'complete':True,'model':'jev-1.13.0','version':TAXONOMY_VERSION,'cases':50,'eligible':20,'incorrect_auto':0}}
        self.reservations=[];self.settlements=[];self.allow=True;self.state={}
    def get_state(self,key,default=None):return self.validation if key=='validation' else self.state.get(key,default)
    def set_state(self,key,value):self.state[key]=value
    def reserve(self,key,tokens,now):self.reservations.append((key,tokens));return self.allow
    def settle(self,key,tokens):self.settlements.append((key,tokens))
    def next_budget_time(self,now):return now+timedelta(hours=1)

class Client:
    def __init__(self,*,topic='recipes',confidence=.9,probability=.9):
        self.calls=[];self.topic=topic;self.confidence=confidence;self.probability=probability
    def evaluate(self,state,questions):
        self.calls.append((state,questions));answers={}
        for key,question in questions.items():
            choice=('yes' if key=='category_'+self.topic else 'no') if key.startswith('category_') else 'yes';remaining=(1-self.probability)/(len(question['criteria'])-1)
            answers[key]={'type':'choice','choice':choice,'confidence':self.confidence,'probabilities':{label:self.probability if label==choice else remaining for label in question['criteria']}}
        return {'model':'jev-1.13.0','answers':answers,'usage':{'input_tokens':100}}

class CaptureTaxonomyTests(unittest.TestCase):
    setUp=support.AttributedStoreTests.setUp
    git=support.AttributedStoreTests.git
    retain=support.AttributedStoreTests.retain
    find=support.AttributedStoreTests.find
    ignore_raw=support.AttributedStoreTests.ignore_raw
    evidence=support.AttributedStoreTests.evidence
    def setup_taxonomy(self):
        self.ignore_raw();object.__setattr__(self.vault,'triage_config',TriageConfig(enabled=True,mode='automatic'))
        self.store=Store();self.client=Client();self.now=datetime.now(timezone.utc)+timedelta(seconds=1)
    def record(self,text='Баранина, лаваш и йогурт: смешать и запечь в духовке.',**kwargs):
        return self.vault.capture_memory(content=text,purpose='record',**kwargs)['path']
    def run_job(self):return process_capture_taxonomy(self.vault,self.store,self.client,lambda:self.now)
    def test_idle_lease_does_not_advance_wiki_generation(self):
        self.setup_taxonomy()
        initial = self.vault.mutations.read_generation()
        for _ in range(3):
            self.assertEqual(self.run_job()['state'], 'idle')
        self.assertEqual(self.vault.mutations.read_generation(), initial)
        self.assertEqual(self.client.calls, [])

    def test_recipe_discovery_labels_original_bytes_and_trust_unchanged(self):
        self.setup_taxonomy();path=self.record();before=(self.root/path).read_bytes()
        self.assertEqual(self.find('recipies')[0],[])
        self.assertEqual(self.run_job()['state'],'completed');self.assertEqual((self.root/path).read_bytes(),before)
        items,_=self.find('recipies');self.assertEqual([i['path'] for i in items],[path])
        self.assertEqual(items[0]['categories'],['recipes']);self.assertIn('lamb',items[0]['tags']);self.assertIn('taxonomy',items[0]['rank_signals'])
        self.assertFalse(items[0]['verified']);self.assertFalse(items[0]['eligible_for_verification']);self.assertEqual(items[0]['trust_zone'],'untrusted')
        self.assertEqual(self.run_job()['state'],'idle');self.assertEqual(len(self.client.calls),1)
        self.assertEqual(len(self.store.reservations),1);self.assertEqual(self.store.settlements[0][1],100)
        self.assertEqual(self.find('смешать')[0][0]['categories'],['recipes'])
        result=self.vault.recall_context('recipes',include_semantic=False,refresh_index=False)
        self.assertEqual(result['attributed_context'][0]['path'],path)
        for key in ('recommended_context','related_context','recent_context','verification'):
            self.assertNotIn(path,str(result.get(key,{})))
    def test_stale_original_scope_and_date_never_bypass_eligibility(self):
        self.setup_taxonomy();path=self.record(scope='project:food',observed_at='2026-01-01');self.run_job()
        self.assertEqual(self.find('recipes',scope='project:other')[0],[]);self.assertEqual(self.find('recipes',as_of='2020-01-01')[0],[])
        self.assertEqual(len(self.find('recipes',scope='project:food')[0]),1)
        (self.root/path).write_bytes((self.root/path).read_bytes()+b'tamper');self.assertEqual(self.find('recipes')[0],[])
    def test_unvalidated_disabled_preview_and_budget_gate(self):
        self.setup_taxonomy();self.record();self.store.validation['taxonomy']['valid']=False
        self.assertEqual(self.run_job()['state'],'unvalidated');self.assertEqual(self.client.calls,[])
        self.store.validation['taxonomy']['valid']=True
        object.__setattr__(self.vault,'triage_config',replace(self.vault.triage_config,mode='preview'));self.assertEqual(self.run_job()['state'],'disabled')
        object.__setattr__(self.vault,'triage_config',replace(self.vault.triage_config,mode='automatic'));self.store.allow=False
        self.assertEqual(self.run_job()['state'],'budget');self.assertEqual(self.client.calls,[])
    def test_low_confidence_and_low_probability_do_not_label(self):
        self.setup_taxonomy();self.record('Lamb oven cooking.')
        self.client=Client(confidence=.74);self.assertEqual(self.run_job()['state'],'completed');self.assertEqual(self.find('recipes')[0],[])
        self.record('Chicken oven cooking.');self.client=Client(probability=.74)
        self.assertEqual(self.run_job()['state'],'completed');self.assertEqual(self.find('recipes')[0],[])
    def test_provider_failure_backs_off_without_raising_or_raw_errors(self):
        self.setup_taxonomy();self.record()
        with patch.object(self.client,'evaluate',side_effect=TypeSafeError('transient')):self.assertEqual(self.run_job()['state'],'retry')
        self.assertEqual(self.run_job()['state'],'idle');self.assertEqual(self.store.settlements[0][1],None)
        self.now+=timedelta(hours=2);self.assertEqual(self.run_job()['state'],'completed')
    def test_restricted_or_review_originals_are_not_sent_to_provider(self):
        self.setup_taxonomy()
        for kwargs in ({'privacy':'sensitive'},{'trust_zone':'external'},{'page_type':'person'}):self.record(**kwargs)
        self.vault.capture_memory(content='Lamb oven instructions',purpose='request_review')
        for _ in range(5):self.run_job()
        self.assertEqual(self.client.calls,[])
    def test_change_during_provider_prevents_label_application(self):
        self.setup_taxonomy();path=self.record();original=self.client.evaluate
        def mutate(state,questions):
            response=original(state,questions);(self.root/path).write_bytes((self.root/path).read_bytes()+b'changed');return response
        self.client.evaluate=mutate;self.assertEqual(self.run_job()['state'],'skipped');self.assertEqual(self.find('recipes')[0],[])
    def test_multipassage_requires_complete_coverage_and_retains_independent_subjects(self):
        self.setup_taxonomy();self.record('Lamb oven cooking. '*400)
        self.assertEqual(self.run_job()['state'],'pending');self.assertEqual(self.find('recipes')[0],[])
        self.client.topic='technology'
        for _ in range(4):self.run_job()
        self.assertEqual(self.find('recipes')[0][0]['categories'],['recipes','technology']);self.assertGreater(len(self.client.calls),1)

    def test_tags_are_independently_gated(self):
        self.setup_taxonomy();self.record();evaluate=self.client.evaluate
        def weak_lamb(state,questions):
            response=evaluate(state,questions)
            for key,question in questions.items():
                if key.startswith('tag_') and question['instructions']['tag']=='lamb':
                    response['answers'][key]['confidence']=.74
            return response
        self.client.evaluate=weak_lamb;self.run_job()
        item=self.find('recipes')[0][0]
        self.assertNotIn('lamb',item['tags']);self.assertIn('oven',item['tags'])

    def test_literal_only_match_also_returns_completed_labels(self):
        self.setup_taxonomy();self.record('Roast lamb in oven.\nAdd cardamom.');self.run_job()
        item=self.find('cardamom')[0][0]
        self.assertEqual(item['categories'],['recipes']);self.assertEqual(item['rank_signals'],['lexical'])

    def test_recipe_subject_outranks_english_technical_recipe_words(self):
        self.setup_taxonomy()
        recipe=self.record('Фарш баранины смешать с луком. Кебабы запекать в духовке.')
        self.run_job()
        self.client.topic='technology'
        for i in range(11):
            self.record(f'Cool recipes for Python cache deployment {i}.')
            self.run_job()
        items,_=self.find('cool recipes')
        self.assertEqual(items[0]['path'],recipe)

    def test_same_record_is_not_sent_concurrently(self):
        self.setup_taxonomy();self.record();evaluate=self.client.evaluate;seen=[]
        def nested(state,questions):
            seen.append(self.run_job()['state']);return evaluate(state,questions)
        self.client.evaluate=nested
        self.assertEqual(self.run_job()['state'],'completed');self.assertEqual(seen,['idle'])

    def test_validation_revocation_during_request_blocks_publication(self):
        self.setup_taxonomy();self.record();evaluate=self.client.evaluate
        def revoked(state,questions):
            response=evaluate(state,questions);self.store.validation['taxonomy']['valid']=False;return response
        self.client.evaluate=revoked
        self.assertEqual(self.run_job()['state'],'disabled');self.assertEqual(self.find('recipes')[0],[])

    def test_registry_backup_retains_subject_metadata(self):
        self.setup_taxonomy();path=self.record();self.run_job()
        from second_brain_mcp.attributed_capture_store import snapshot_records,DB_REL
        from second_brain_mcp.attributed_capture_recall import attributed_capture_context
        from pathlib import Path
        import tempfile,shutil
        with tempfile.TemporaryDirectory() as directory:
            restored=Path(directory);shutil.copytree(self.root/'raw',restored/'raw')
            (restored/'.second-brain-state').mkdir();snapshot_records(self.root,restored/DB_REL)
            self.assertEqual(attributed_capture_context(restored,'recipes')[0][0]['path'],path)

    def test_background_worker_reconcile_dispatches_capture(self):
        self.setup_taxonomy();path=self.record()
        from second_brain_mcp.triage_worker import TriageWorker
        worker=TriageWorker(self.vault,self.store,self.client,self.vault.triage_config,clock=lambda:self.now)
        with patch('second_brain_mcp.triage_worker.seed_backlog',return_value={'next_cursor':''}):worker._reconcile()
        self.assertEqual(self.find('recipes')[0][0]['path'],path)

    def test_grounded_tag_in_one_passage_survives_absence_elsewhere(self):
        self.setup_taxonomy();self.record('Lamb oven cooking. '+('Preparation details. '*220))
        self.assertEqual(self.run_job()['state'],'pending');evaluate=self.client.evaluate
        def absent(state,questions):
            response=evaluate(state,questions)
            for key,answer in response['answers'].items():
                if key.startswith('tag_'):
                    answer.update(choice='no',probabilities={'yes':.05,'no':.9,'unclear':.05})
            return response
        self.client.evaluate=absent
        for _ in range(3):self.run_job()
        self.assertIn('lamb',self.find('recipes')[0][0]['tags'])

    def test_scope_filters_labels_before_candidate_cap(self):
        self.setup_taxonomy();target=self.record('Target dish.',scope='project:food');self.run_job()
        self.record('Other dish.',scope='project:other');self.run_job()
        with patch('second_brain_mcp.attributed_capture_recall.MAX_CANDIDATES',1):
            items,_=self.find('recipes',scope='project:food')
        self.assertEqual([item['path'] for item in items],[target])

    def test_over_one_hundred_other_scope_matches_cannot_crowd_target(self):
        self.setup_taxonomy();target=self.record('Target dish.',scope='project:food');self.run_job()
        for index in range(101):
            self.record('Oven dish '+str(index),scope='project:other');self.run_job()
        items,_=self.find('recipes oven',scope='project:food')
        self.assertEqual([item['path'] for item in items],[target])

    def test_historical_filter_precedes_taxonomy_cap(self):
        self.setup_taxonomy();self.record('Recent dish.',observed_at='2026-11-01');self.run_job()
        from second_brain_mcp.capture_taxonomy import search_capture_taxonomy
        self.assertEqual(search_capture_taxonomy(self.root,'recipes',as_of='2020-01-01')[0],[])

    def test_future_dated_original_is_labelled_for_later_discovery(self):
        self.setup_taxonomy()
        start=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()
        path=self.record('Lamb oven cooking.',valid_from=start)
        self.assertEqual(self.run_job()['state'],'pending')
        self.assertEqual(self.client.calls,[])
        self.assertEqual(self.find('recipes')[0],[])
        later=datetime.now(timezone.utc)+timedelta(days=2)
        self.now=later
        class LaterDateTime(datetime):
            @classmethod
            def now(cls,tz=None):return later if tz else later.replace(tzinfo=None)
        with patch('second_brain_mcp.attributed_capture_recall.datetime',LaterDateTime):
            self.assertEqual(self.run_job()['state'],'completed')
        self.assertEqual(self.find('recipes',as_of=later.isoformat())[0][0]['path'],path)

if __name__=='__main__':unittest.main()
