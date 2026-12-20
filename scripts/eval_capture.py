#!/usr/bin/env python3
"""Evaluate explicit-purpose capture in a temporary vault with local fixtures."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.eval_attributed_capture import load_cases, run_case


def evaluate(root: Path, cases_path: Path) -> dict:
    """root resolves fixtures only; all application writes use temporary vaults."""
    path=cases_path if cases_path.is_absolute() else root/cases_path
    cases=load_cases(path)
    reports=[]
    for case in cases:
        try:
            result=run_case(case)
        except Exception as exc:
            result={'id':case['id'],'passed':False,'operational_error':type(exc).__name__+': '+str(exc),'checks':{}}
        reports.append({'id':case['id'],'category':case['category'],'passed':result['passed'],
                        'operational_error':result['operational_error'],
                        'checks':result['checks']})
    return {'case_count':len(cases),'passed_count':sum(r['passed'] for r in reports),
            'failed_count':sum(not r['passed'] for r in reports),
            'passed':bool(reports) and all(r['passed'] for r in reports),'cases':reports}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--cases',type=Path,default=Path('tests/evals/capture_cases.jsonl'))
    args=parser.parse_args();report=evaluate(args.root,args.cases)
    print(json.dumps(report,indent=2,sort_keys=True))
    return 0 if report['passed'] else 1


if __name__=='__main__':raise SystemExit(main())
