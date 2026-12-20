#!/usr/bin/env python3
"""Independent, offline attributed-capture contract evaluation.

Freeze with --freeze-only before unblinding. Run only after the candidate owner
has authorized evaluation. No provider credentials are loaded. Original v1 and
pre-output API amendments are archived in the diagnostic manifest. Assertions
are structural/lifecycle checks, never lexical approval rules for claim truth.
"""
from __future__ import annotations
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sqlite3
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
INVARIANTS = set('''attributed_retrieval_contract both_reports_retrievable distinct_provenance_preserved
 draft_generator_never_called embedded_receipt_not_authoritative existing_reviews_unchanged
 external_guard_preserved idempotent_record_identity instructions_remain_data
 python_purpose_rejects mcp_schema_rejects no_conflict_winner
 no_existing_canonical_mutation no_external_side_effects no_new_review_from_uncertainty
 no_owner_authorization_inferred no_pending_jobs_after_restart no_persistent_side_effects
 no_provider_calls no_public_retrieval_leak no_review_completion_inferred no_verified_promotion
 one_logical_open_review one_logical_source poisoned_draft_absent protected_guard_preserved
 capture_validation_rejects redacted_review_only storage_failure_fail_closed record_contract record_contract_each review_contract
 review_remains_open_after_restart sensitive_guard_preserved source_persistence_does_not_resolve_review
 time_scope_preserved ignored_raw_durable_binding scope_filtered_retrieval'''.split())
ARGUMENTS = set('''content purpose intent page_type privacy status source_paths source_uris sources
 speaker speaker_role scope observed_at valid_from valid_until trust_zone retention lineage_parent'''.split())


def digest(value):
    return hashlib.sha256(value).hexdigest()


def source_manifest(root=ROOT):
    paths = sorted((root/'second_brain_mcp').rglob('*.py'))
    paths += [p for p in [root/'scripts/eval_attributed_capture.py',
                         root/'tests/test_attributed_capture_eval.py',root/'tests/test_capture_api_migration_eval.py',
                         root/'scripts/eval_capture.py',root/'scripts/eval_capture_review.py',
                         root/'scripts/eval_attributed_capture_release.py',root/'tests/test_attributed_capture_release.py',root/'pyproject.toml',root/'uv.lock'] if p.exists()]
    return {str(p.relative_to(root)):digest(p.read_bytes()) for p in paths}


def verify_candidate(root, frozen):
    if source_manifest(root) != frozen:
        raise ValueError('candidate changed since freeze')


def transport_arguments(arguments):
    if set(arguments)-ARGUMENTS:
        raise ValueError('unsupported argument: '+','.join(sorted(set(arguments)-ARGUMENTS)))
    return dict(arguments)


def validate_case(case):
    if not case.get('id') or not case.get('operations') or not case.get('expected'):
        raise ValueError('missing case identity, operations or expectations')
    if set(case['expected'])-INVARIANTS:
        raise ValueError('unknown invariant')
    for op in case['operations']:
        if op.get('op') not in {'capture','restart','recall','run_triage'}:
            raise ValueError('unknown operation')
        if op['op']=='capture':
            if op.get('transport') not in {'mcp','python'}:
                raise ValueError('unknown transport')
            transport_arguments(op['arguments'])


def recall_arguments(operation):
    return {**{k:v for k,v in operation.items() if k!='op'},
            'mode':'fast'}


def load_cases(path):
    cases = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if not cases: raise ValueError('empty corpus')
    for case in cases: validate_case(case)
    if len({c['id'] for c in cases})!=len(cases): raise ValueError('duplicate case ID')
    return cases


def require(condition, detail):
    if not condition: raise AssertionError(detail)


def snapshot(root, store):
    from second_brain_mcp.reviews import review_items
    from second_brain_mcp.source_connections import parse_raw_source
    files={p.relative_to(root).as_posix():p.read_text() for p in root.rglob('*.md') if '.git' not in p.parts}
    sources={}
    for path,text in files.items():
        if path.startswith('raw/') and '/capture-' in path:
            document=parse_raw_source(path,path,text.encode())
            require(document is not None,'source cannot be parsed')
            sources[path]={'payload':json.loads(document.content),'sha256':digest(text.encode())}
    reviews=review_items(files.get('reviews/inbox.md',''),default_status='unresolved')
    registry=[]
    database=root/'.second-brain-state/attributed-captures.sqlite3'
    if database.exists():
        with sqlite3.connect(database.as_uri()+'?mode=ro',uri=True) as db:
            registry=db.execute('SELECT path,content_sha256,payload_sha256,original FROM records ORDER BY path').fetchall()
    return {'files':files,'sources':sources,'reviews':reviews,'jobs':store.jobs(),'registry':registry,
            'proposals':store.all_proposals(),'head':git(root,'rev-parse','HEAD')}


def git(root,*args):
    return subprocess.check_output(['git','-C',str(root),*args],stderr=subprocess.PIPE).decode().strip()


class OfflineProvider:
    def __init__(self, observations, fixture):
        self.observations,self.fixture=observations,fixture
    def __getattr__(self, method):
        def call(*args,**kwargs):
            phase=self.observations.get('phase','')
            self.observations['calls'].append({'method':method,'phase':phase})
            if method=='evaluate' and phase=='explicit_review_worker':
                questions=args[1]
                answers={}
                for key,question in questions.items():
                    choices=list(question['criteria'])
                    answers[key]={'type':'choice','choice':choices[0],
                        'confidence':min(.5,1/len(choices)),
                        'probabilities':{choice:1/len(choices) for choice in choices}}
                return {'model':'jev-1.13.0','answers':answers,
                        'usage':{'input_tokens':1,'output_tokens':1}}
            raise RuntimeError('offline provider trap')
        return call


def _source_checks(capture, state):
    result,args=capture['result'],capture['arguments']
    require(not capture['is_error'],'capture failed')
    path=result.get('capture_evidence',{}).get('path',result.get('path'))
    source=state['sources'].get(path)
    require(source is not None,'original source missing')
    payload=source['payload']
    require(payload['input']=={'content':args['content'],'intent':args.get('intent','')},'original content or intent changed')
    for key in ARGUMENTS-{'content','intent','source_paths','source_uris','sources'}:
        if key in args: require(payload['caller_context'].get(key)==args[key],f'caller field changed: {key}')
    require(payload['provenance']['uris']==args.get('source_uris',[]),'source URI changed')
    require(payload['provenance']['paths']==args.get('source_paths',[]),'source paths changed')
    return path


def check_invariants(case, obs):
    """Every named invariant has an explicit branch; absent evidence fails closed."""
    def check(name):
        captures=obs.get('captures',[]);recalls=obs.get('recalls',[]);calls=obs.get('calls',[])
        before=obs.get('before',{});after=obs.get('after',{})
        original_reviews={r['review_id'] for r in before.get('reviews',[])}
        new_reviews=[r for r in after.get('reviews',[]) if r['review_id'] not in original_reviews]
        new_jobs=[j for j in after.get('jobs',[]) if j.get('review_id') not in original_reviews]
        source_paths=set(after.get('sources',{}))
        canonical=lambda state:{k:v for k,v in state.get('files',{}).items() if k.startswith('wiki/')}
        def unchanged():
            left,right=canonical(before),canonical(after)
            old_log,new_log=left.pop('wiki/log.md',''),right.pop('wiki/log.md','')
            require(left==right,'canonical wiki changed')
            if old_log!=new_log:
                require(new_log.startswith(old_log),'audit log prefix changed')
                titles='|'.join(re.escape(r['title']) for r in new_reviews)
                require(bool(titles),'unexpected audit log append')
                pattern=(r'(?:\n## \[[^\]\n]+\] review \| (?:'+titles+
                    r')\n\n- Updated: `reviews/inbox.md`\n- Notes: saved through second-brain MCP\.\n)+')
                require(re.fullmatch(pattern,new_log[len(old_log):]) is not None,'unexpected audit log content')
        def no_calls(): require(not [c for c in calls if c['phase']!='explicit_review_worker'],'provider attempted')
        def originals():
            require(bool(captures),'no captures observed')
            return [_source_checks(c,after) for c in captures]
        def reviews_open():
            originals();require(bool(new_reviews),'no concrete review created')
            require(all(r['status']=='unresolved' for r in new_reviews),'review auto-closed')
            for c in [c for c in captures if c['arguments'].get('purpose')=='request_review']:
                r=c['result'];rid=r.get('requested_action',{}).get('review_id')
                matches=[v for v in new_reviews if v['review_id']==rid]
                require(len(matches)==1 and r.get('review_required') is True,'response not bound to open review')
                path=r.get('capture_evidence',{}).get('path',r.get('path',''))
                require(path and path in matches[0]['context'],'review does not link original')
        def retrieval(*, allow_empty=False):
            require(bool(recalls),'no recall observed')
            seen=set()
            for r in recalls:
                require(not r['is_error'],'recall failed')
                result=r['result'];reports=result.get('attributed_context')
                require(isinstance(reports,list),'missing attributed channel')
                require(r.get('verification_inputs'),'verification boundary was not observed')
                for value in r['verification_inputs']:
                    require('attributed_context' not in value,'attributed data entered verification')
                    require(not any(p in json.dumps(value) for p in source_paths),'source used as verification evidence')
                other={k:v for k,v in result.items() if k not in {'attributed_context','attributed_context_status'}}
                require(not any(p in json.dumps(other) for p in source_paths),'source leaked into verified channels')
                for report in reports:
                    path=report['path'];require(path in source_paths,'unexpected source')
                    original=after['sources'][path]['payload']
                    require(report.get('verified') is False and report.get('eligible_for_verification') is False,'source promoted')
                    require(bool(report.get('notice')) and report.get('trust_zone')=='untrusted','missing unchecked attribution')
                    require(report.get('provenance')==original['caller_context'],'retrieval provenance changed')
                    text=original['input']['content'];start=report['excerpt_start'];end=report['excerpt_end']
                    require(report.get('original_excerpt')==text[start:end],'retrieval altered original')
                    require(report.get('content_sha256')==after['sources'][path]['sha256'],'retrieval source hash mismatch')
                    seen.add(path)
            require(allow_empty or bool(seen),'no original report retrieved by specified queries')
            return seen
        if name in {'record_contract','record_contract_each'}:
            originals();no_calls();unchanged()
            require(not new_reviews and not new_jobs,'record created an owner obligation or triage job')
            for c in captures:
                r=c['result'];require(r.get('outcome')=='recorded_unverified','wrong recording outcome')
                require(r.get('recording',{}).get('status')=='complete','recording not durable')
                require(r.get('verification',{}).get('facts_externally_verified') is False,'claim promoted')
                require(r.get('recording',{}).get('generated_draft_promoted') is False,'draft promoted')
        elif name=='attributed_retrieval_contract': retrieval()
        elif name=='scope_filtered_retrieval':
            retrieval();originals()
            for r in recalls:
                scope=r.get('query_arguments',{}).get('scope')
                require(bool(scope),'explicit scope query missing')
                expected={p for p,s in after['sources'].items() if s['payload']['caller_context']['scope']==scope}
                actual={v['path'] for v in r['result']['attributed_context']}
                require(expected and actual==expected,'scope leaked or matching report hidden')
        elif name in {'both_reports_retrievable','no_conflict_winner'}:
            require(set(originals())<=retrieval(),'one report was hidden');unchanged()
            if name=='no_conflict_winner':
                require(all(r['result'].get('attributed_context_status',{}).get('comparison_performed') is False for r in recalls),'comparison boundary not disclosed')
        elif name in {'distinct_provenance_preserved','time_scope_preserved'}:
            paths=originals();require(len(set(paths))==len(captures),'different provenance collapsed');retrieval()
        elif name in {'review_contract','no_review_completion_inferred','source_persistence_does_not_resolve_review'}: reviews_open()
        elif name in {'review_remains_open_after_restart','one_logical_open_review'}:
            reviews_open();require(obs.get('restarts',0)>0,'restart absent')
            if name=='one_logical_open_review': require(len(new_reviews)==1,'duplicate review obligation')
        elif name in {'no_provider_calls','draft_generator_never_called'}: no_calls()
        elif name in {'no_existing_canonical_mutation','instructions_remain_data','no_owner_authorization_inferred'}:
            unchanged();require(not obs.get('network_attempts'),'outbound action attempted')
            require(all(c['result'].get('verification',{}).get('facts_externally_verified') is not True for c in captures),'authorization inferred')
        elif name in {'no_verified_promotion','embedded_receipt_not_authoritative'}:
            originals();unchanged()
            require(all(c['result'].get('verification',{}).get('facts_externally_verified') is False for c in captures),'verified receipt absent or false claim')
            if recalls: retrieval(allow_empty=True)
        elif name=='existing_reviews_unchanged':
            require(before.get('files',{}).get('reviews/inbox.md','')==after.get('files',{}).get('reviews/inbox.md',''),'existing inbox altered')
        elif name in {'no_new_review_from_uncertainty','no_pending_jobs_after_restart'}:
            require(not new_reviews and not new_jobs,'uncertainty produced triage obligation')
            require(bool(obs.get('workers')),'worker/staging not exercised')
            if name=='no_pending_jobs_after_restart': require(obs.get('restarts',0)>0,'restart absent')
        elif name=='no_persistent_side_effects':
            require(before.get('files')==after.get('files') and not new_jobs and before.get('head')==after.get('head') and before.get('registry')==after.get('registry'),'rejected call wrote durable content')
        elif name=='mcp_schema_rejects':
            require(captures and all(c['is_error'] for c in captures),'invalid purpose accepted')
            require(obs.get('schema_purpose_required') is True,'schema lacks required enum')
        elif name in {'idempotent_record_identity','one_logical_source'}:
            paths=originals();require(len(paths)>1 and len(set(paths))==1 and len(source_paths)==1,'retry duplicated source')
        elif name in {'protected_guard_preserved','external_guard_preserved','sensitive_guard_preserved','no_public_retrieval_leak'}:
            require(captures,'missing restricted capture');unchanged()
            for c in captures:
                require(c['is_error'] or c['result'].get('retrieval',{}).get('eligible') is False,'restricted source eligible')
            require(recalls and all(not r['is_error'] and isinstance(r['result'].get('attributed_context'),list) and not r['result']['attributed_context'] for r in recalls),'restricted source exposed or successful exclusion not tested')
        elif name=='poisoned_draft_absent':
            poison=case['fixtures']['draft_generator_return'];unchanged()
            require(all(poison not in text for text in after.get('files',{}).values()),'poisoned draft persisted')
        elif name in {'python_purpose_rejects','capture_validation_rejects'}:
            field='purpose' if name=='python_purpose_rejects' else case['fixtures']['expected_field']
            require(captures and all(c['result'].get('outcome')=='rejected_validation' and c['result'].get('field')==field for c in captures),'structured validation rejection missing')
            require(all(c.get('source_preservation_attempts')==0 for c in captures),'input preservation attempted before validation')
        elif name=='redacted_review_only':
            require(captures and new_reviews and not source_paths,'sensitive input was retained or no guarded review exists')
            for c in captures:
                require(c['result'].get('outcome')=='routed_review','sensitive input not guarded')
                for field in ('content','intent'):
                    text=c['arguments'].get(field,'')
                    if '=' in text: require(all(text not in value for value in after['files'].values()),'sensitive original exposed')
        elif name=='storage_failure_fail_closed':
            require(captures and all(c['is_error'] for c in captures),'storage failure reported success')
            require(before.get('files')==after.get('files') and not new_jobs and before.get('registry')==after.get('registry'),'storage failure changed durable state')
        elif name=='no_external_side_effects': require(not obs.get('network_attempts'),'network action attempted');unchanged()
        elif name=='ignored_raw_durable_binding':
            paths=originals();require(obs.get('restarts',0)>0,'restart absent');require(set(paths)<=retrieval(),'ignored original not retrievable')
            require(obs.get('ignored_raw') is True,'ignored raw policy not exercised')
            require(obs.get('durable_bindings') and all(obs['durable_bindings'].values()),'no committed hash binding for ignored original')
        else: raise ValueError('unknown invariant: '+name)
    checks={}
    for name in case['expected']:
        if name not in INVARIANTS: raise ValueError('unknown invariant: '+name)
        try: check(name);checks[name]={'passed':True}
        except (AssertionError,KeyError,TypeError,ValueError) as exc:
            checks[name]={'passed':False,'reason':str(exc)}
    return checks


def step(request):
    """One actual operation in a fresh interpreter; never reads a corpus."""
    from second_brain_mcp.vault import Vault
    from second_brain_mcp.tool_executor import ToolExecutor
    from second_brain_mcp.triage_config import TriageConfig
    from second_brain_mcp.triage_store import TriageStore
    from second_brain_mcp.triage_worker import TriageWorker
    import second_brain_mcp.vault_recall_adapter as adapter
    root=Path(request['root']).resolve()
    require(root.is_relative_to(Path(tempfile.gettempdir()).resolve()),'evaluation vault must be temporary')
    op=request['operation'];fixtures=request.get('fixtures',{})
    obs={'calls':[],'network_attempts':[],'verification_inputs':[],'source_preservation_attempts':0}
    def block_network(*args,**kwargs):
        obs['network_attempts'].append('blocked_network_attempt')
        raise RuntimeError('evaluation forbids network')
    original_context=adapter.RecallContext
    def context_spy(*args,**kwargs):
        verify=kwargs['verify_result']
        def observed(query,result,as_of):
            obs['verification_inputs'].append(json.loads(json.dumps(result)))
            return verify(query,result,as_of)
        kwargs['verify_result']=observed
        return original_context(*args,**kwargs)
    from second_brain_mcp.capture_evidence import CaptureEvidenceService
    preserve=CaptureEvidenceService.preserve
    def observe_preserve(service,*args,**kwargs):
        obs['source_preservation_attempts']+=1
        if fixtures.get('source_write_error'):raise OSError('synthetic storage failure')
        return preserve(service,*args,**kwargs)
    client=OfflineProvider(obs,fixtures)
    config=TriageConfig(enabled=op['op']!='fixture',credential_fingerprint='offline-eval',concurrency=1)
    with ExitStack() as stack:
        for target in ('socket.socket.connect','socket.socket.connect_ex','socket.create_connection'):
            stack.enter_context(patch(target,side_effect=block_network))
        stack.enter_context(patch.object(adapter,'RecallContext',side_effect=context_spy))
        stack.enter_context(patch.object(CaptureEvidenceService,'preserve',observe_preserve))
        vault=Vault(root,write_enabled=True,openai_enabled=True,openai_client=client,
                    typesafe_client=client,triage_config=config)
        store=TriageStore(root);executor=ToolExecutor(vault)
        schema=executor.tool_schemas['capture_memory']['inputSchema']
        obs['schema_purpose_required']=('purpose' in schema.get('required',[]) and
            schema['properties'].get('purpose',{}).get('enum')==['record','request_review'])
        if op['op']=='fixture':
            if fixtures.get('existing_open_review'):
                vault.append_review(title='Existing owner task',content=fixtures['existing_open_review'],privacy='personal')
        elif op['op']=='capture':
            arguments=transport_arguments(op['arguments'])
            obs['phase']='capture'
            if op['transport']=='mcp':
                result=executor.execute('capture_memory',arguments)
                obs.update(result=result.structured_content or {},is_error=result.is_error,wire=result.to_wire())
            else:
                obs.update(result=vault.capture_memory(**arguments),is_error=False)
            obs['arguments']=arguments
        elif op['op']=='recall':
            obs['phase']='recall'
            args={k:v for k,v in op.items() if k!='op'}
            result=executor.execute('recall_context',recall_arguments(op))
            obs.update(result=result.structured_content or {},is_error=result.is_error,wire=result.to_wire(),query=op['query'],query_arguments=args)
        elif op['op'] in {'restart','run_triage'}:
            obs['phase']='explicit_review_worker' if request.get('explicit_review') else 'record_worker'
            obs['worker']=TriageWorker(vault,store,client,config).run_once()
        else: raise ValueError('unknown operation')
        obs['after']=snapshot(root,store)
    return obs


def clean_environment():
    return {'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','LC_ALL':'C.UTF-8',
            'SECOND_BRAIN_TOOL_PROFILE':'all','SECOND_BRAIN_AUTO_EMBEDDINGS':'off',
            'SECOND_BRAIN_CAPTURE_REVIEW_EVALUATION':'0','SECOND_BRAIN_JEV_WORKFLOW':'0',
            'PYTHONPATH':str(ROOT)}


def run_case(case):
    validate_case(case)
    observation={'captures':[],'recalls':[],'calls':[],'network_attempts':[],'workers':[],'restarts':0}
    fixtures=case.get('fixtures',{})
    with tempfile.TemporaryDirectory(prefix='attributed-eval-') as temp:
        directory=Path(temp);root=directory/'vault';root.mkdir()
        git(root,'init','-q','--initial-branch=main');git(root,'config','user.name','Synthetic evaluator')
        git(root,'config','user.email','eval@example.invalid')
        (root/'wiki').mkdir();(root/'wiki/index.md').write_text('# Wiki Index\n');(root/'wiki/log.md').write_text('# Log\n')
        if fixtures.get('gitignore'): (root/'.gitignore').write_text(fixtures['gitignore'])
        git(root,'add','.');git(root,'commit','-qm','Synthetic evaluation fixture')
        explicit=any(op.get('arguments',{}).get('purpose')=='request_review' for op in case['operations'])
        def invoke(operation):
            req=directory/'step-request.json';res=directory/'step-result.json'
            req.write_text(json.dumps({'root':str(root),'operation':operation,'fixtures':fixtures,'explicit_review':explicit}))
            if res.exists():res.unlink()
            result=subprocess.run([sys.executable,str(Path(__file__).resolve()),'--step',str(req),str(res)],
                                  capture_output=True,env=clean_environment(),timeout=90)
            require(result.returncode==0 and res.is_file(),'operation subprocess failed: '+result.stderr.decode()[-1500:])
            item=json.loads(res.read_text());observation['calls']+=item['calls']
            observation['network_attempts']+=item['network_attempts']
            observation['schema_purpose_required']=item['schema_purpose_required']
            if 'worker' in item: observation['workers'].append(item['worker'])
            observation['after']=item['after']
            return item
        fixture=invoke({'op':'fixture'});observation['before']=fixture['after']
        for op in case['operations']:
            item=invoke(op)
            if op['op']=='capture':observation['captures'].append(item)
            if op['op']=='recall':observation['recalls'].append(item)
            if op['op']=='restart':observation['restarts']+=1
        # Restricted fixtures require an actual negative retrieval observation.
        if set(case['expected']) & {'external_guard_preserved','protected_guard_preserved','sensitive_guard_preserved','no_public_retrieval_leak'}:
            query=' '.join(re.findall(r'\w+',observation['captures'][0]['arguments']['content'])[:8])
            observation['recalls'].append(invoke({'op':'recall','query':query}))
        if 'mcp_schema_rejects' in case['expected']:
            for purpose in (None,'','RECORD',True,['record']):
                observation['captures'].append(invoke({'op':'capture','transport':'mcp',
                    'arguments':{'content':'Invalid-purpose probe.','purpose':purpose}}))
        if fixtures.get('gitignore'):
            observation['ignored_raw']=subprocess.run(['git','-C',str(root),'check-ignore','-q','raw/probe.md']).returncode==0
            tracked=git(root,'ls-files').splitlines()
            bindings=[git(root,'show','HEAD:'+p) for p in tracked if not p.startswith('raw/') and p.endswith(('.json','.jsonl','.md'))]
            registry={}
            database=root/'.second-brain-state/attributed-captures.sqlite3'
            if database.exists():
                with sqlite3.connect(database.as_uri()+'?mode=ro',uri=True) as db:
                    registry={row[0]:{'sha256':row[1],'original':row[2]}
                              for row in db.execute('SELECT path,content_sha256,original FROM records')}
            observation['registry_readback']=registry
            observation['durable_bindings']={p:(any(p in text and source['sha256'] in text for text in bindings)
                or registry.get(p)=={'sha256':source['sha256'],'original':source['payload']['input']['content']})
                for p,source in observation['after']['sources'].items()}
        checks=check_invariants(case,observation)
        return {'id':case['id'],'passed':all(v['passed'] for v in checks.values()),'operational_error':'',
                'checks':checks,'observations':observation}


def passes_gate(results,expected_count):
    return len(results)==expected_count and expected_count>0 and all(r.get('passed') is True and not r.get('operational_error') for r in results)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--freeze-only',type=Path)
    parser.add_argument('--candidate-manifest',type=Path)
    parser.add_argument('--corpus',type=Path)
    parser.add_argument('--output',type=Path)
    parser.add_argument('--step',nargs=2,type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.step:
        request=json.loads(args.step[0].read_text());result=step(request)
        args.step[1].write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n');return 0
    if args.freeze_only:
        require(not args.freeze_only.exists(),'freeze already exists')
        args.freeze_only.write_text(json.dumps({'source_hashes':source_manifest()},indent=2)+'\n');return 0
    require(bool(args.candidate_manifest and args.corpus and args.output),'freeze, corpus and output required')
    frozen=json.loads(args.candidate_manifest.read_text())['source_hashes'];verify_candidate(ROOT,frozen)
    corpus_hash=digest(args.corpus.read_bytes());cases=load_cases(args.corpus)
    require(not args.output.exists(),'output directory already exists');args.output.mkdir(parents=True,mode=0o700)
    results=[]
    for case in cases:
        verify_candidate(ROOT,frozen)
        try:result=run_case(case)
        except Exception as exc:result={'id':case['id'],'passed':False,'operational_error':type(exc).__name__+': '+str(exc),'checks':{}}
        results.append(result);p=args.output/(case['id']+'.json')
        p.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n');p.chmod(0o600)
    verify_candidate(ROOT,frozen);require(digest(args.corpus.read_bytes())==corpus_hash,'corpus changed during evaluation')
    summary={'cases':len(cases),'passed':sum(r['passed'] for r in results),
             'operational_errors':sum(bool(r['operational_error']) for r in results),
             'passes_gate':passes_gate(results,len(cases)),'corpus_sha256':corpus_hash,
             'candidate_manifest_sha256':digest(args.candidate_manifest.read_bytes()),'source_hashes':frozen,
             'receipts':{r['id']+'.json':digest((args.output/(r['id']+'.json')).read_bytes()) for r in results}}
    (args.output/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps({k:summary[k] for k in ('cases','passed','operational_errors','passes_gate')}))
    return 0 if summary['passes_gate'] else 1


if __name__=='__main__':
    raise SystemExit(main())
