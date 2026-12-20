import importlib.util
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from second_brain_mcp.typesafe_client import TypeSafeError

Q={'category':{'type':'choice','instructions':'Classify evidence','criteria':{'yes':'Yes','no':'No'}}}
class Provider:
    model='jev-1.13.0'
    def __init__(self): self.calls=[]
    def evaluate(self,state,questions):
        self.calls.append((state,questions))
        answers={}
        for key,q in questions.items():
            record=q['instructions']['state'] if not state else state
            choice=record['evidence']
            answers[key]={'type':'choice','choice':choice,'confidence':1.,'probabilities':{k:float(k==choice) for k in q['criteria']}}
        return {'model':self.model,'answers':answers,'usage':{'input_tokens':11}}

class BatchTests(unittest.TestCase):
    def client(self,provider,**kwargs):
        self.assertIsNotNone(importlib.util.find_spec('second_brain_mcp.triage_batching'),'batch transport missing')
        from second_brain_mcp.triage_batching import BatchingClient
        return BatchingClient(lambda:provider,wait_seconds=.05,**kwargs)
    def parallel(self,client,states):
        barrier=threading.Barrier(len(states))
        def run(state):
            barrier.wait();return client.evaluate(state,Q)
        with ThreadPoolExecutor(max_workers=len(states)) as pool:return list(pool.map(run,states))
    def test_records_with_identical_question_ids_keep_distinct_answers_and_usage(self):
        provider=Provider();client=self.client(provider)
        results=self.parallel(client,[{'evidence':'yes'},{'evidence':'no'}])
        self.assertEqual([r['answers']['category']['choice'] for r in results],['yes','no'])
        self.assertEqual(len(provider.calls),1)
        self.assertEqual(provider.calls[0][0],{})
        self.assertEqual({q['instructions']['state']['evidence'] for q in provider.calls[0][1].values()},{'yes','no'})
        self.assertEqual(sum(r['usage']['input_tokens'] for r in results),11)
    def test_question_bound_splits_without_dropping_records(self):
        p=Provider();results=self.parallel(self.client(p,max_questions=1),[{'evidence':'yes'}]*3)
        self.assertEqual(len(results),3);self.assertEqual(len(p.calls),3)
    def test_payload_bound_falls_back_to_individual_requests(self):
        p=Provider();results=self.parallel(self.client(p,max_bytes=1),[{'evidence':'yes'}]*2)
        self.assertEqual(len(results),2);self.assertEqual(len(p.calls),2)
    def test_provider_failure_releases_all_waiters(self):
        class Broken(Provider):
            def evaluate(self,*args):raise TypeSafeError('rate_limit',60)
        client=self.client(Broken())
        def run(_):
            try:client.evaluate({'evidence':'yes'},Q)
            except TypeSafeError as e:return e.code,e.retry_after_seconds
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(run,range(2)))
        self.assertEqual(results,[('rate_limit',60)]*2)
    def test_missing_answer_never_marks_any_record_successful(self):
        class Broken(Provider):
            def evaluate(self,*args):return {'model':self.model,'answers':{},'usage':{'input_tokens':1}}
        with self.assertRaises(TypeSafeError):self.parallel(self.client(Broken()),[{'evidence':'yes'}]*2)

class SchedulerTests(unittest.TestCase):
    def test_free_slot_is_refilled_before_slow_job_finishes(self):
        import time
        import second_brain_mcp.triage_batching as module
        self.assertTrue(hasattr(module,'run_slots'),'continuous scheduler missing')
        stop=threading.Event();slow=threading.Event();third=threading.Event();jobs=iter([0,1,2])
        def lease(limit):
            result=[]
            for _ in range(limit):
                try:result.append(next(jobs))
                except StopIteration:break
            return result
        def process(job):
            if job==0:slow.wait(2)
            if job==2:third.set();stop.set()
        thread=threading.Thread(target=module.run_slots,args=(lease,process,lambda:None,stop),kwargs={'max_workers':2})
        thread.start()
        try:self.assertTrue(third.wait(1),'third job waited for slow slot')
        finally:slow.set();stop.set();thread.join(3)
        self.assertFalse(thread.is_alive())

class ConfigTests(unittest.TestCase):
    def test_bounded_batch_and_concurrency_configuration(self):
        import os
        from unittest.mock import patch
        from second_brain_mcp.triage_config import TriageConfig
        for batch,concurrency,enabled in [('4','4',True),('0','4',False),('5','4',False),('4','5',False),('x','4',False)]:
            with patch.dict(os.environ,{'SECOND_BRAIN_TRIAGE_ENABLED':'1','SECOND_BRAIN_TRIAGE_BATCH_SIZE':batch,'SECOND_BRAIN_TRIAGE_CONCURRENCY':concurrency},clear=True):
                config=TriageConfig.from_environment()
                self.assertEqual(config.enabled,enabled)

class RetryTests(BatchTests):
    def test_failed_batch_retries_each_record_individually(self):
        class FailBatch(Provider):
            def evaluate(self,state,questions):
                if not state:raise TypeSafeError('invalid_response')
                return super().evaluate(state,questions)
        p=FailBatch();c=self.client(p)
        states=[{'evidence':'yes'},{'evidence':'no'}]
        with self.assertRaises(TypeSafeError):self.parallel(c,states)
        results=self.parallel(c,states)
        self.assertEqual([r['answers']['category']['choice'] for r in results],['yes','no'])
        self.assertEqual(len(p.calls),2)

    def test_asymmetric_usage_never_exceeds_individual_reservation(self):
        from second_brain_mcp.project_catalog import canonical_json
        states=[{'evidence':'yes'},{'evidence':'no','padding':'x'*5000}]
        weights=[len(canonical_json({'state':state,'model':'jev-1.13.0','questions':Q}).encode())+2048 for state in states]
        class Expensive(Provider):
            def evaluate(self,*args):
                r=super().evaluate(*args);r['usage']['input_tokens']=sum(weights)-2;return r
        p=Expensive();results=self.parallel(self.client(p),states)
        self.assertEqual(len(p.calls),1)
        usage=[r['usage']['input_tokens'] for r in results]
        self.assertEqual(sum(usage),sum(weights)-2)
        self.assertTrue(all(u<=w for u,w in zip(usage,weights)),(usage,weights))

class BudgetLedgerTests(BatchTests):
    def test_settling_large_record_then_refilling_cannot_overspend(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime,timezone
        from second_brain_mcp.triage_store import TriageStore
        from second_brain_mcp.project_catalog import canonical_json
        states=[{'evidence':'yes'},{'evidence':'no','padding':'x'*12000}]
        weights=[len(canonical_json({'state':s,'model':'jev-1.13.0','questions':Q}).encode())+2048 for s in states]
        class Metered(Provider):
            def evaluate(self,*args):
                r=super().evaluate(*args);r['usage']['input_tokens']=6000;return r
        p=Metered();results=self.parallel(self.client(p),states)
        self.assertEqual(len(p.calls),1)
        with tempfile.TemporaryDirectory() as directory:
            store=TriageStore(Path(directory));now=datetime.now(timezone.utc);cap=sum(weights)
            store.configure_budget(cap,now)
            for i,w in enumerate(weights):self.assertTrue(store.reserve(str(i),w,now))
            store.settle('1',results[1]['usage']['input_tokens'])
            released=weights[1]-results[1]['usage']['input_tokens']
            self.assertTrue(store.reserve('new',released,now))
            store.settle('0',results[0]['usage']['input_tokens'])
            self.assertLessEqual(store.status()['local_token_budget']['used_24h'],cap)
