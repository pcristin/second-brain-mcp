"""Pure action gates; confidence never grants authority or changes source facts."""
from __future__ import annotations
from datetime import datetime,timezone
import uuid
from .project_catalog import canonical_json,sha256
from .typesafe_client import validate_result,TypeSafeError


def classify_bundle(client,bundle:dict,*,reserve_request,settle_request,completed_passages:dict|None=None,max_requests:int=1)->dict:
    requests_by_key={r['request_key']:r for r in bundle['requests']}
    progress={}
    for key,value in (completed_passages or {}).items():
        if key not in requests_by_key:continue
        try:
            validate_result(value,requests_by_key[key]['questions'],bundle['model'])
            if value['start'] != requests_by_key[key]['passage_start'] or value['end'] != requests_by_key[key]['passage_end']:
                continue
            progress[key]=value
        except (TypeSafeError,KeyError,TypeError):
            continue
    if bundle['reasons']:
        return {'complete':True,'decision':None,'passage_results':{}}
    sent=0
    for request in bundle['requests']:
        key=request['request_key']
        if key in progress:continue
        if sent>=max_requests:break
        request_id=key+'-'+uuid.uuid4().hex
        if not reserve_request(request_id,request['estimated_tokens']):break
        try:
            result=client.evaluate(request['state'],request['questions'])
            validate_result(result,request['questions'],bundle['model'])
            settle_request(request_id,result['usage']['input_tokens'])
        except BaseException:
            settle_request(request_id,None)
            raise
        progress[key]={'model':result['model'],'answers':result['answers'],'usage':result['usage'],'start':request['passage_start'],'end':request['passage_end']}
        sent+=1
    complete=all(r['request_key'] in progress for r in bundle['requests']) and bool(bundle['requests'])
    if not complete:return {'complete':False,'decision':None,'passage_results':progress}
    answers={}
    for qid in bundle['questions']:
        values=[progress[r['request_key']]['answers'][qid] for r in bundle['requests']]
        from .memory_taxonomy import aggregate_answer
        answers[qid]=aggregate_answer(qid,values)
    decision={'source_hashes':bundle['source_hashes'],'candidate_hashes':bundle['candidate_hashes'],'candidate_fingerprints':bundle['candidate_fingerprints'],'catalog_sha256':bundle['catalog_sha256'],'input_fingerprint':bundle['input_fingerprint'],'provider':'typesafe','model':bundle['model'],'policy_version':bundle['policy_version'],'answers':answers,'passage_results':progress,'coverage':{'examined_bytes':sum(p['end']-p['start'] for p in progress.values()),'total_bytes':bundle['coverage']['total_bytes'],'complete':bundle['coverage']['complete']},'created_at':datetime.now(timezone.utc).isoformat(),'usage':{'input_tokens':sum(p['usage']['input_tokens'] for p in progress.values())},'reasons':[],'taxonomy_proposals':bundle.get('taxonomy_proposals',[])}
    return {'complete':True,'decision':decision,'passage_results':progress}


AUTO_METADATA_MIN=.75

def _answer_ok(answer, threshold=.95):
    return bool(answer and answer.get('consistent') and answer.get('choice') not in {'unclear','multiple'} and answer.get('confidence',0)>=threshold and answer.get('selected_probability',0)>=threshold)


def evaluate_eligibility(decision:dict,bundle:dict,validation:dict)->dict:
    if not decision:return {'actions':[],'reasons':bundle['reasons']}
    reasons=list(bundle['reasons'])
    if any(decision.get(k)!=bundle.get(k) for k in ('model','policy_version')):reasons.append('stale_policy')
    if not bundle['candidate_coverage_complete']:reasons.append('candidate_coverage_incomplete')
    if bundle['lifecycle'].get('expired') or bundle['lifecycle'].get('not_yet_valid'):reasons.append('stale_lifecycle')
    if not decision['coverage']['complete']:reasons.append('coverage_incomplete')
    valid=(validation.get('valid') is True and validation.get('model')==decision['model'] and validation.get('policy_version')==decision['policy_version'] and validation.get('cases',0)>=50 and validation.get('eligible',0)>=20 and validation.get('incorrect_auto')==0)
    if not valid:reasons.append('evaluation_unvalidated')
    if any(a['choice']=='conflicting' for q,a in decision['answers'].items() if q.startswith('relationship_')):reasons.append('conflict')
    actions=[]
    category=decision['answers']['category']
    category_reasons=list(reasons)
    if not _answer_ok(category,AUTO_METADATA_MIN):category_reasons.append('confidence_or_abstention')
    if bundle['provenance']['trust_zone'] in {'external','untrusted'} and category['choice'] not in {'source_evidence','temporary','unclear'}:
        category_reasons.append('authority_mismatch')
    actions.append({'action':'classify','category':category['choice'],'required_questions':['category'],'eligible':not category_reasons,'reasons':sorted(set(category_reasons))})
    from .triage_taxonomy import taxonomy_actions
    actions.extend(taxonomy_actions(decision,bundle,validation,reasons))
    primary=decision['answers']['project'];known={p['project_id'] for p in bundle['catalog']['projects']}
    memberships=[]
    if primary['choice'] in known:memberships.append((primary['choice'],'project'))
    for q,a in decision['answers'].items():
        if q.startswith('secondary_') and a['choice']=='yes':memberships.append((q.removeprefix('secondary_'),q))
    proofs={}
    for pid,qid in memberships:proofs.setdefault(pid,[]).append(qid)
    for pid,qids in proofs.items():
        qid=max(qids,key=lambda q:(_answer_ok(decision['answers'][q],AUTO_METADATA_MIN),min(decision['answers'][q]['confidence'],decision['answers'][q]['selected_probability'])))
        item_reasons=list(reasons)
        if not bundle['catalog_complete']:item_reasons.append('catalog_incomplete')
        if not _answer_ok(decision['answers'][qid],AUTO_METADATA_MIN):item_reasons.append('confidence_or_abstention')
        if pid not in known:item_reasons.append('unknown_project')
        actions.append({'action':'membership','project_id':pid,'required_questions':[qid],'eligible':not item_reasons,'reasons':sorted(set(item_reasons))})
    if primary['choice'] in {'unclear','multiple'} and not memberships:
        actions.append({'action':'membership','project_id':'','required_questions':['project'],'eligible':False,'reasons':['ambiguous_project']})
    for i,candidate in enumerate(bundle['candidates']):
        qid='relationship_'+str(i);answer=decision['answers'][qid]
        if answer['choice']=='duplicate':
            proof=candidate['evidence_equal'] and candidate['handled'] and bundle['candidate_coverage_complete'] and bundle['coverage']['complete']
            duplicate_reasons=[] if proof else ['duplicate_not_proven']
            if not _answer_ok(answer):duplicate_reasons.append('confidence_or_abstention')
            actions.append({'action':'exact_duplicate','target_path':candidate['path'],'required_questions':[qid],'eligible':not duplicate_reasons,'reasons':duplicate_reasons})
        if answer['choice']=='conflicting':actions.append({'action':'conflict_review','target_path':candidate['path'],'required_questions':[qid],'eligible':False,'reasons':['conflict']})
    return {'actions':actions,'reasons':sorted(set(reasons))}


def build_proposals(job:dict,bundle:dict,decision:dict,eligibility:dict)->list[dict]:
    proposals=[]
    decision_sha256=sha256(canonical_json(decision).encode())
    compact={k:v for k,v in decision.items() if k!='passage_results'}
    compact['answers']={qid:{k:v for k,v in answer.items() if k!='passage_answers'} for qid,answer in decision['answers'].items()}
    for action in eligibility['actions']:
        proposal={**action,'title':bundle['metadata'].get('title',bundle['path']),'provenance':bundle['provenance'],'lifecycle':bundle['lifecycle'],'project_name':next((p['name'] for p in bundle['catalog']['projects'] if p['project_id']==action.get('project_id')),''),'job_id':job['job_id'],'path':bundle['path'],'raw_path':bundle['raw_path'],'source_hashes':bundle['source_hashes'],'candidate_hashes':bundle['candidate_hashes'],'candidate_fingerprints':bundle['candidate_fingerprints'],'catalog_sha256':bundle['catalog_sha256'],'input_fingerprint':bundle['input_fingerprint'],'model':bundle['model'],'policy_version':bundle['policy_version'],'review_id':job.get('review_id',''),'citations':list(bundle['source_hashes']),'decision':decision,'active':True}
        proposal['decision']=compact;proposal['decision_sha256']=decision_sha256
        proposal['proposal_id']=sha256(canonical_json(proposal).encode())
        proposals.append(proposal)
    return proposals
