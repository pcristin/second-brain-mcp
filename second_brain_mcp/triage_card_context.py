"""Local, hash-checked excerpts and recorded alternatives for owner decisions."""
from .frontmatter import parse_frontmatter,strip_frontmatter
from .project_catalog import sha256,canonical_json,load_project_catalog
from .triage_evidence import safe_evidence_path,sensitive_text,input_fingerprint,owned_metadata_for
from .trust_policy import is_protected_memory

def excerpt(root,path,hashes,fingerprints=None):
    try:
        raw=safe_evidence_path(root,path).read_bytes()
        if sha256(raw)!=hashes.get(path) and input_fingerprint(raw,owned_metadata=owned_metadata_for(root,path))!=(fingerprints or {}).get(path):return 'Evidence has changed; refresh this review before deciding.'
        text=raw.decode();meta=parse_frontmatter(text) or {}
        if meta.get('privacy','personal') not in {'personal','public'} or is_protected_memory(path,meta) or sensitive_text(text):return 'This evidence needs a private local review.'
        lines=[line.strip() for line in strip_frontmatter(text).splitlines() if line.strip() and not line.startswith('#') and not line.startswith('Related:')]
        body=' '.join(lines)
        return body[:500]+('…' if len(body)>500 else '') if body else 'No readable evidence excerpt is available.'
    except (ValueError,OSError,UnicodeError):return 'Evidence excerpt unavailable; use Details to inspect its source.'

def enrich_card(store,proposal):
    result=dict(proposal)
    judgment=store.get_state('owner_assessment:'+proposal['proposal_id'])
    if judgment:result['owner_judgment']=judgment
    result['excerpt']=excerpt(store.root,proposal['path'],proposal.get('source_hashes',{}))
    if proposal.get('target_path'):result['other_excerpt']=excerpt(store.root,proposal['target_path'],proposal.get('candidate_hashes',{}),proposal.get('candidate_fingerprints',{}))
    if proposal.get('action')=='classify' and 'stale_lifecycle' in proposal.get('reasons',[]):return result
    job=store.status(proposal['job_id'])['job'] if proposal.get('job_id') else None
    decision=(job or {}).get('decision') or {}
    if not decision or sha256(canonical_json(decision).encode())!=proposal.get('decision_sha256'):return result
    qid=next(iter(proposal.get('required_questions',[])),'project')
    values=decision.get('answers',{}).get(qid,{}).get('passage_answers',[])
    if len(values)!=1:return result  # Do not blend probabilities across archive passages.
    probabilities=values[0].get('probabilities',{});choice=values[0].get('choice')
    names={p['project_id']:p['name'] for p in load_project_catalog(store.root)['projects']}
    names.update({'none':'No project association','multiple':'Several projects','unclear':'Insufficient evidence','no':'No association','yes':'Project association'})
    result['alternatives']=[{'label':names.get(key,key.replace('_',' ')),'probability':probability} for key,probability in sorted(probabilities.items(),key=lambda x:x[1],reverse=True) if key!=choice and probability>0][:2]
    return result
