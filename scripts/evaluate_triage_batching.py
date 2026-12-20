#!/usr/bin/env python3
"""Compare unbatched and batched classification on the independently labeled fixtures.

Never applies provider decisions or registers a production validation result.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
import json
from pathlib import Path
import sys
import threading
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.evaluate_triage import run_cases,evaluate_cases
from scripts.drain_embedding_queue import load_env_file
from second_brain_mcp.triage_batching import BatchingClient
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.typesafe_client import TypeSafeHttpClient

class Meter:
    def __init__(self,client):
        self.client=client;self.model=client.model;self.calls=0;self.tokens=0;self.errors={};self.lock=threading.Lock()
    def evaluate(self,state,questions):
        with self.lock:self.calls+=1
        try:result=self.client.evaluate(state,questions)
        except Exception as error:
            with self.lock:self.errors[getattr(error,'code',type(error).__name__)+':'+getattr(error,'detail','')]=self.errors.get(getattr(error,'code',type(error).__name__)+':'+getattr(error,'detail',''),0)+1
            raise
        with self.lock:self.tokens+=result['usage']['input_tokens']
        return result

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file',type=Path,required=True)
    parser.add_argument('--budget-root',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();load_env_file(args.env_file)
    cases=json.loads((Path(__file__).resolve().parents[1]/'tests/fixtures/triage/cases.json').read_text())
    store=TriageStore(args.budget_root);report={'observed_at':datetime.now(timezone.utc).isoformat()};decisions={}
    for mode in ('individual','batched'):
        meter=Meter(TypeSafeHttpClient());client=BatchingClient(lambda:meter) if mode=='batched' else meter
        start=time.monotonic()
        def run(case):
            result=run_cases([case],client,budget_store=store)[0]
            for attempt in range(2):
                if result.get('error') not in {'invalid_response','transient'}:break
                time.sleep(.1*(attempt+1))
                result=run_cases([case],client,budget_store=store)[0]
            return result
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(run,cases))
        decisions[mode]=results
        validation=evaluate_cases(cases,results,model='jev-1.13.0',policy_version='jev-project-v2')
        report[mode]={'seconds':round(time.monotonic()-start,3),'errors':meter.errors,'decisions':results,'http_calls':meter.calls,'input_tokens':meter.tokens,'validation':validation}
    report['action_differences']=[{'id':a['id'],'individual':a['auto_actions'],'batched':b['auto_actions']} for a,b in zip(decisions['individual'],decisions['batched']) if set(a['auto_actions'])!=set(b['auto_actions'])]
    report['eligible_for_rollout']=all(report[mode]['validation']['valid'] for mode in ('individual','batched')) and report['batched']['http_calls']<report['individual']['http_calls']
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({k:{kk:vv for kk,vv in v.items() if kk not in {'validation','decisions'}} if k in ('individual','batched') else v for k,v in report.items()}))
    return 0 if report['eligible_for_rollout'] else 1
if __name__=='__main__':raise SystemExit(main())
