"""Escalate genuinely low confidence judgments; keep intermediate signals in audit."""
from .project_catalog import canonical_json,sha256

OWNER_REVIEW_BELOW=.50
ROUTING_VERSION='jev-owner-consequential-v2'


def answer_score(proposal):
    answers=proposal.get('decision',{}).get('answers',{})
    values=[answers.get(q,{}) for q in proposal.get('required_questions',[])]
    if not values or any('confidence' not in a or 'selected_probability' not in a for a in values):return None
    return min(min(a['confidence'],a['selected_probability']) for a in values)


def assessment(proposal,store):
    result=store.get_state('owner_assessment:'+proposal.get('proposal_id',''),{}) if store else {}
    return result if result.get('routing_version')==ROUTING_VERSION else {}


def needs_owner_review(proposal,store=None):
    action=proposal.get('action')
    if action=='operational_review':return False
    if proposal.get('lifecycle',{}).get('status') in {'archived','resolved'}:return False
    score=answer_score(proposal)
    if action=='membership':
        # Uncertain project assignment changes no facts and needs no owner choice.
        # Leave it unassigned in the decision audit, below the metadata auto gate.
        return False
    validity=action=='classify' and 'stale_lifecycle' in proposal.get('reasons',[])
    relationship=action in {'conflict_review','exact_duplicate'} and proposal.get('target_path') and not proposal.get('eligible')
    if not validity and not relationship:return False
    # A category score is not confidence about validity. Validity has its own question.
    if relationship and (score is None or score>=OWNER_REVIEW_BELOW):return False
    result=assessment(proposal,store)
    if not result:return False  # No owner task before the contextual check finishes.
    contextual=min(result.get('confidence',0),result.get('selected_probability',0))
    # Quieting an alert changes no facts. Model-selected history/compatibility stays
    # auditable even when uncertain, rather than forcing the owner to verify history.
    if result.get('choice') != 'owner_judgment':return False
    if validity:return contextual<OWNER_REVIEW_BELOW
    return True


def context_check_pending(proposal,store=None):
    if proposal.get('lifecycle',{}).get('status') in {'archived','resolved'}:return False
    validity=proposal.get('action')=='classify' and 'stale_lifecycle' in proposal.get('reasons',[])
    score=answer_score(proposal)
    relationship=proposal.get('action') in {'conflict_review','exact_duplicate'} and not proposal.get('eligible') and score is not None and score<OWNER_REVIEW_BELOW
    return bool((validity or relationship) and not assessment(proposal,store))


def pair_key(proposal,store=None):
    recorded=assessment(proposal,store).get('pair_key')
    if recorded:return recorded
    target=proposal.get('target_path')
    if not target:return proposal.get('proposal_id','')
    source=proposal.get('path','')
    hashes={source:proposal.get('source_hashes',{}).get(source,proposal.get('input_fingerprint','')),
            target:proposal.get('candidate_hashes',{}).get(target,proposal.get('candidate_fingerprints',{}).get(target,''))}
    return sha256(canonical_json(hashes).encode())


def owner_proposals(proposals,store=None):
    selected=[p for p in proposals if p.get('active',True) and needs_owner_review(p,store)]
    eligible=selected+(store.all_proposals(active_only=True) if store and any(p.get('target_path') for p in selected) else [])
    pairs={}
    for p in eligible:
        if p.get('active',True) and p.get('target_path') and needs_owner_review(p,store):
            key=pair_key(p,store);pairs[key]=min(pairs.get(key,p['proposal_id']),p['proposal_id'])
    return [p for p in selected if not p.get('target_path') or pairs.get(pair_key(p,store))==p['proposal_id']]
