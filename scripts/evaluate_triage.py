#!/usr/bin/env python3
"""Evaluate independently labeled Jev cases; incomplete or erroneous runs stay preview."""
from datetime import datetime,timezone
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.project_catalog import canonical_json,sha256

def evaluate_cases(cases,decisions,*,model,policy_version):
    errors=[];results=[];eligible=0;incorrect=0
    case_ids=[c.get('id') for c in cases];decision_ids=[d.get('id') for d in decisions]
    if len(set(case_ids))!=len(case_ids) or len(set(decision_ids))!=len(decision_ids) or set(case_ids)!=set(decision_ids):errors.append('missing_or_duplicate_cases')
    by_id={d.get('id'):d for d in decisions}
    for case in cases:
        decision=by_id.get(case.get('id'),{})
        expected=case.get('expected_actions');actual=decision.get('auto_actions')
        if decision.get('error') or not case.get('label_provenance') or not isinstance(expected,list) or not isinstance(actual,list) or not all(isinstance(a,str) for a in expected+actual) or decision.get('model')!=model or decision.get('policy_version')!=policy_version:
            errors.append('invalid_case_or_version');results.append({'id':case.get('id'),'complete':False});continue
        wrong=sorted(set(actual)-set(expected))
        eligible+=len(set(actual));incorrect+=len(wrong)
        results.append({'id':case['id'],'complete':True,'eligible':len(actual),'incorrect_auto':wrong,'expected_actions':expected,'auto_actions':actual})
    return {'model':model,'policy_version':policy_version,'cases':len(cases),'eligible':eligible,'incorrect_auto':incorrect,'valid':not errors and len(cases)>=50 and eligible>=20 and incorrect==0 and model in {'jev-1.13.0','jev-1.14.0'} and policy_version=='jev-project-v2','case_results':results,'dataset_sha256':sha256(canonical_json(cases).encode()),'created_at':datetime.now(timezone.utc).isoformat(),'errors':sorted(set(errors))}

def run_cases(cases,client,*,budget_store,model='jev-1.13.0'):
    import tempfile
    from second_brain_mcp.vault import Vault
    from second_brain_mcp.frontmatter import yaml_scalar
    from second_brain_mcp.triage_evidence import build_triage_bundle
    from second_brain_mcp.triage_policy import classify_bundle,evaluate_eligibility
    from second_brain_mcp.typesafe_client import TypeSafeError
    decisions=[]
    # Provisional gate here measures policy candidates, never authorizes a production write.
    profile={'valid':True,'model':model,'policy_version':'jev-project-v2','cases':50,'eligible':20,'incorrect_auto':0}
    for case in cases:
        with tempfile.TemporaryDirectory(prefix='jev-eval-') as directory:
            root=Path(directory);(root/'wiki/projects').mkdir(parents=True)
            for project in case.get('projects',[]):
                fields={'title':project['name'],'type':'project','entity_kind':'project_definition','project_id':project['project_id'],'description':project['description'],'privacy':'personal','trust_zone':'canonical','aliases_json':'[]','definition_paths_json':'[]','status':'active'}
                (root/'wiki/projects'/('project-'+project['project_id']+'.md')).write_text('---\n'+'\n'.join(k+': '+yaml_scalar(v) for k,v in fields.items())+'\n---\n# '+project['name']+'\n')
            fields={'title':case['title'],'type':case.get('page_type','decision'),'privacy':case.get('privacy','personal'),'trust_zone':case.get('trust_zone','canonical'),**case.get('metadata',{})}
            (root/'wiki/note.md').write_bytes(('---\n'+'\n'.join(k+': '+yaml_scalar(v) for k,v in fields.items())+'\n---\n'+case['evidence']+'\n').encode())
            if case.get('candidate'):
                candidate_fields={**fields,'title':case['title']}
                (root/'wiki/candidate.md').write_text('---\n'+'\n'.join(k+': '+yaml_scalar(v) for k,v in candidate_fields.items())+'\n---\n'+case['candidate']+'\n')
            from second_brain_mcp.triage_config import TriageConfig
            vault=Vault(root,triage_config=TriageConfig(model=model));bundle=build_triage_bundle(vault,'wiki/note.md')
            if case.get('coverage_complete') is False:bundle['reasons'].append('context_incomplete')
            decision={'id':case['id'],'model':model,'policy_version':'jev-project-v2','auto_actions':[]}
            try:
                result=classify_bundle(client,bundle,reserve_request=lambda rid,tokens:budget_store.reserve(rid,tokens,datetime.now(timezone.utc)),settle_request=budget_store.settle,max_requests=1000)
                if result['decision']:
                    policy=evaluate_eligibility(result['decision'],bundle,profile)
                    decision['auto_actions']=[a['action']+':'+str(a.get('category') or a.get('project_id') or a.get('target_path')) for a in policy['actions'] if a['eligible']]
                    decision['provider_decision']=result['decision']
                elif not result['complete']:decision['error']='budget_or_partial'
            except TypeSafeError as error:decision['error']=error.code
            decisions.append(decision)
    return decisions

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases',type=Path,required=True);parser.add_argument('--decisions',type=Path,required=True)
    parser.add_argument('--live',action='store_true');parser.add_argument('--budget-root',type=Path)
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--register-root',type=Path)
    parser.add_argument('--model', choices=['jev-1.13.0','jev-1.14.0'], default='jev-1.13.0')
    args=parser.parse_args(argv)
    if args.live:
        if not args.budget_root:parser.error('--live requires --budget-root for shared token reservations')
        from second_brain_mcp.typesafe_client import TypeSafeHttpClient
        from second_brain_mcp.triage_store import TriageStore
        decisions=run_cases(json.loads(args.cases.read_text()),TypeSafeHttpClient(model=args.model),budget_store=TriageStore(args.budget_root),model=args.model)
        args.decisions.write_text(json.dumps(decisions,ensure_ascii=False,indent=2)+'\n')
    report=evaluate_cases(json.loads(args.cases.read_text()),json.loads(args.decisions.read_text()),model=args.model,policy_version='jev-project-v2')
    args.output.write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n')
    if args.register_root:
        from second_brain_mcp.triage_store import TriageStore
        TriageStore(args.register_root).set_state('validation',report)
    print(json.dumps({k:report[k] for k in ('cases','eligible','incorrect_auto','valid','dataset_sha256')}));return 0 if report['valid'] else 1

if __name__=='__main__':raise SystemExit(main())
