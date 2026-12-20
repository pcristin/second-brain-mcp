"""Owner-only compact Telegram review cards and durable at-most-one blind dispatch."""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
from .reviews import review_items
from .triage_evidence import exact_review_block
from .project_catalog import sha256
from .triage_review_selection import owner_proposals,pair_key
from .triage_card_context import enrich_card

OPENCLAW = os.environ.get("SECOND_BRAIN_OPENCLAW_BIN", "openclaw")
CONFIG = Path(os.environ.get("SECOND_BRAIN_OPENCLAW_CONFIG", Path.home() / ".openclaw/openclaw.json"))

def escape(value):
    """Literal dynamic text for OpenClaw's default Telegram Markdown parser."""
    text=' '.join(str(value).split())
    if '<' in text or '>' in text:
        # Rich rendering restores escaped HTML tags outside code spans.
        fence='`'*(1+max((len(run) for run in re.findall(r'`+',text)),default=0))
        return fence+' '+text+' '+fence
    return re.sub(r'([\\`*_{}\[\]()#+\-.!|~&])',r'\\\1',text)

def configured_owner(path=CONFIG):
    config=json.loads(Path(path).read_text())
    telegram=config.get('channels',{}).get('telegram',{})
    allowed=telegram.get('allowFrom',[])
    owners=[str(x).removeprefix('telegram:') for x in allowed if re.fullmatch('[0-9]+',str(x).removeprefix('telegram:'))]
    if len(owners)!=1:raise ValueError('owner_configuration_ambiguous')
    return owners[0]

def callback_is_owner(*,sender_id,chat_id,chat_type,owner_id):
    return bool(re.fullmatch('[0-9]+',str(owner_id)) and str(sender_id)==str(owner_id)==str(chat_id) and chat_type=='private')

REASONS={'confidence_or_abstention':'Jev found a possible match but is not certain enough to apply it automatically.',
    'conflict':'Two notes may disagree. Your judgment is needed before changing either claim.',
    'stale_lifecycle':'The recorded validity dates need checking.',
    'duplicate_not_proven':'These notes may repeat the same information. This is not an exact duplicate proven locally.',
    'candidate_coverage_incomplete':'The related-note comparison is incomplete.',
    'coverage_incomplete':'Only part of the evidence has been examined.',
    'provider_invalid_response':'Jev returned an invalid result; classification is paused.',
    'auth':'The Jev credential needs operator attention.',
    'not_configured':'The Jev credential is not configured.',
    'evaluation_unvalidated':'This model or policy has not passed its automatic-action evaluation.',
    'provider_rate_limit':'Jev is rate-limiting requests; classification is paused.',
    'provider_transient':'Jev could not complete the request after retries.',
    'local_processing_failed':'Local processing failed; the saved memory is still available.'}

def review_reason(proposal):
    return ' '.join(REASONS.get(reason,'This proposal needs an evidence check before proceeding.') for reason in proposal.get('reasons',[])) or 'Check this proposed association against the evidence.'

def score_text(proposal):
    if proposal.get('action')=='classify' and 'stale_lifecycle' in proposal.get('reasons',[]):return ''
    answers=(proposal.get('decision') or {}).get('answers',{})
    qid=next(iter(proposal.get('required_questions',[])),'category')
    answer=answers.get(qid,{})
    if not answer:return ''
    confidence=answer.get('confidence');probability=answer.get('selected_probability')
    return 'Jev confidence '+str(round(confidence*100))+'/100; selected-option probability '+str(round(probability*100))+'%.' if isinstance(confidence,(int,float)) and isinstance(probability,(int,float)) else ''

def compact_text(value,limit):
    """Bound the preview without paraphrasing or hiding that evidence is truncated."""
    text=' '.join(str(value).split())
    if len(text)<=limit:return text
    prefix=text[:limit-1]
    if ' ' in prefix:prefix=prefix.rsplit(' ',1)[0]
    return prefix+'…'

def render_review_card(review,proposal):
    rid=review['review_id']
    if not re.fullmatch('[0-9a-f]{16}',rid) or proposal.get('review_id')!=rid:raise ValueError('review_binding')
    can_apply=proposal.get('active',False) and proposal['action'] in {'classify','membership'} and set(proposal.get('reasons',[]))<={'confidence_or_abstention','evaluation_unvalidated'} and not proposal['path'].startswith('reviews/') and proposal.get('category')!='unclear' and (proposal['action']!='membership' or bool(proposal.get('project_id')))
    project=str(proposal.get('project_name') or proposal.get('project_id') or '')
    title=escape(compact_text(str(proposal.get('title') or review['title']).removeprefix('Triage verification: ').removesuffix(' '+rid),110))
    reason=review_reason(proposal)
    heading='Which category fits this memory?'
    rationale='Apply sets the category to '+str(proposal.get('category','')).replace('_',' ')+'.'
    if proposal['action']=='membership':
        heading='Link this memory to '+compact_text(project,70)+'?' if can_apply else 'Which project does this belong to?'
        rationale='Apply link adds the project association. Resolve closes this review without adding it. The memory text stays as it is.' if can_apply else 'Inspect the source and identify the project before changing its association.'
    operational=proposal['action']=='operational_review'
    if operational:
        heading='Classification needs attention'
        rationale='Retry requeues classification after recovery. The saved text is preserved.'
    elif proposal['action']=='conflict_review':
        heading='Which claim is current?'
        rationale='Compare the two claims. Review wording lets you specify a correction; Resolve closes the review without rewriting either note.'
    elif proposal['action']=='exact_duplicate':
        heading='Do these notes add different information?'
        rationale='Compare this possible duplicate. Resolve closes the review; neither note is merged or deleted.'
    elif not can_apply:
        rationale='Review wording lets you specify a correction. Resolve closes the review without rewriting the memory.'
    if 'stale_lifecycle' in proposal.get('reasons',[]):
        heading='Is this still current?'
        dates='; '.join(key.replace('_',' ')+': '+str(proposal.get('lifecycle',{})[key]) for key in ('valid_from','valid_until') if proposal.get('lifecycle',{}).get(key))
        if dates:reason+=' '+dates+'.'
        rationale='Review wording lets you confirm dates or supply a correction. Resolve closes the review without changing the dates.'
    context=''
    for label,key in (('This note','excerpt'),('Related note','other_excerpt')):
        if proposal.get(key):context+='\n\n**'+label+'**\n> '+escape(compact_text(proposal[key],240))
    if not context and not operational:context='\n\nOpen Details to inspect the source before deciding.'
    alternatives=proposal.get('alternatives',[])
    if alternatives and can_apply:
        context+='\n\nAlso considered: '+escape(compact_text('; '.join(a['label'] for a in alternatives[:2]),150))
    message='**'+escape(heading)+'**\n'+title+'\n\n'+escape(compact_text(reason,260))+context+'\n\n**Your choice**\n'+escape(rationale)
    primary=[{'label':'Retry' if operational else 'Apply link' if can_apply and proposal['action']=='membership' else 'Apply' if can_apply else 'Review wording','value':'review:'+('retry' if operational else 'apply' if can_apply else 'promote')+':'+rid},{'label':'Resolve','value':'review:resolve:'+rid}]
    secondary=[{'label':'Later','value':'review:later:'+rid},{'label':'Details','value':'review:details:'+rid}]
    return {'message':message,'presentation':{'blocks':[{'type':'buttons','buttons':primary},{'type':'buttons','buttons':secondary}]}}

def render_details(review,proposal):
    decision=proposal.get('decision') or {};answers=decision.get('answers',{});coverage=decision.get('coverage',{})
    values=[]
    for qid,answer in answers.items():values.append(escape(qid)+': confidence '+str(answer.get('confidence','unknown'))+', selected probability '+str(answer.get('selected_probability','unknown')))
    evidence='Coverage: '+str(coverage.get('examined_bytes',0))+'/'+str(coverage.get('total_bytes',0))+' bytes; complete '+str(coverage.get('complete',False))+'\n'+escape(', '.join(proposal.get('citations',[])))
    for label,key in (('Memory excerpt','excerpt'),('Related note','other_excerpt')):
        if proposal.get(key):evidence+='\n\n**'+label+'**\n'+escape(proposal[key])
    alternatives=proposal.get('alternatives',[])
    if alternatives:evidence+='\n\nAlternatives: '+escape('; '.join(a['label']+' '+str(round(a['probability']*100))+'%' for a in alternatives))
    judgment=proposal.get('owner_judgment',{})
    if judgment:values.append('Currentness check: '+escape(str(judgment.get('choice','unknown')))+'; confidence '+str(judgment.get('confidence','unknown'))+', selected probability '+str(judgment.get('selected_probability','unknown')))
    provenance=proposal.get('provenance',{});lifecycle=proposal.get('lifecycle',{})
    labels={**{key:provenance.get(key) for key in ('trust_zone','speaker_role','source_uri')},**{key:lifecycle.get(key) for key in ('valid_from','valid_until','observed_at')}}
    evidence+=''.join('\n'+escape(key.replace('_',' '))+': '+escape(str(value)) for key,value in labels.items() if value)
    return '**📌 IDENTITY**\n'+escape(review['title'])+'\n'+escape(review['review_id'])+'\n\n**⚠️ WHY FLAGGED**\n'+escape(review_reason(proposal))+'\n'+'\n'.join(values)+'\n\n**🔗 EVIDENCE**\n'+evidence+'\n\n**💡 RECOMMENDATION**\nVerify the exact stored proposal and current source before applying.'

def send_owner_card(*,owner_id,card,runner=subprocess.run):
    if not re.fullmatch('[0-9]+',str(owner_id)):return {'state':'failed','message_id':None,'reason':'owner_not_configured'}
    argv=[OPENCLAW,'message','send','--channel','telegram','--target',str(owner_id),'--message',card['message'],'--presentation',json.dumps(card['presentation'],ensure_ascii=False),'--json']
    try:
        result=runner(argv,capture_output=True,text=True,timeout=30,check=False)
    except (FileNotFoundError,PermissionError):return {'state':'failed','message_id':None,'reason':'predispatch_failed'}
    except (OSError,subprocess.TimeoutExpired):return {'state':'delivery_unknown','message_id':None,'reason':'acknowledgement_missing'}
    try:
        if result.returncode!=0 or len(result.stdout)>65536:raise ValueError()
        receipt=json.loads(result.stdout)
        payload=receipt.get('payload',{})
        if receipt.get('action')!='send' or receipt.get('channel')!='telegram' or receipt.get('dryRun') or payload.get('ok') is False or str(payload.get('chatId'))!=str(owner_id) or not re.fullmatch('[0-9]+',str(payload.get('messageId',''))):raise ValueError()
        return {'state':'delivered','message_id':str(payload['messageId']),'reason':''}
    except (ValueError,TypeError,AttributeError):return {'state':'delivery_unknown','message_id':None,'reason':'acknowledgement_missing'}

def drain_outbox(store,*,owner_id,runner=subprocess.run,now):
    # A crashed process may have dispatched. Its unacknowledged attempt is never retried.
    with store.connection() as db:
        stale=[dict(r) for r in db.execute("SELECT * FROM attempts WHERE state='sending'") if json.loads(r['data'])['created_at']<=now.timestamp()-60]
    for attempt in stale:store.finish_delivery(attempt['attempt_id'],{'state':'delivery_unknown','message_id':None,'reason':'process_interrupted'})
    with store.connection() as db:notices=[dict(r) for r in db.execute("SELECT * FROM outbox WHERE state IN ('ready','failed') AND not_before<=? ORDER BY notice_id LIMIT 20",(now.timestamp(),))]
    def rank(notice):
        proposals=owner_proposals(store.get_proposals(json.loads(notice['data'])['proposal_ids']),store)
        return min((0 if p['action']=='conflict_review' else 1 if 'stale_lifecycle' in p.get('reasons',[]) else 2 for p in proposals),default=3)
    notices.sort(key=rank)
    generation=store.get_state('last_review',{}).get('completed_at','initial')
    window=store.get_state('owner_review_delivery_window',{})
    if window.get('generation')!=generation:window={'generation':generation,'count':0}
    results=[]
    for notice in notices:
        # Leave excess meaningful notices ready for the next cycle, not another timer wake.
        pending=owner_proposals(store.get_proposals(json.loads(notice['data'])['proposal_ids']),store)
        semantic=bool(pending) and any(p['action']!='operational_review' for p in pending)
        if semantic and window['count']>=3:continue
        try:attempt=store.begin_delivery(notice['notice_id'],now)
        except ValueError:continue
        try:
            text=(store.root/'reviews/inbox.md').read_text();block=exact_review_block(text,notice['review_id'])
            reviews=review_items(block,default_status='unresolved');proposals=store.get_proposals(attempt['proposal_ids'])
            if len(reviews)!=1 or not proposals or not all(p['active'] and p.get('review_id')==notice['review_id'] for p in proposals):raise ValueError()
            for proposal in proposals:
                binding=store.get_state('review_binding:'+proposal['proposal_id'])
                if binding and binding['block_sha256']!=sha256(block.encode()):raise ValueError()
            selected=owner_proposals(proposals,store)
            if not selected:raise ValueError('routine_review')
            proposal=next((p for p in selected if p['action']=='conflict_review'),selected[0])
            failure_key='failure_notice:'+proposal.get('reasons',['unknown'])[0] if proposal['action']=='operational_review' else ''
            if failure_key and store.get_state(failure_key):raise ValueError('failure_grouped')
            pair_identity=pair_key(proposal,store) if proposal.get('target_path') else ''
            card=render_review_card(reviews[0],enrich_card(store,proposal))
            if pair_identity and not store.claim_notice_pair(pair_identity,notice['notice_id'],attempt['attempt_id']):raise ValueError('pair_already_dispatched')
            if semantic:
                # Reserve before dispatch: a process crash consumes the slot conservatively.
                window['count']+=1;store.set_state('owner_review_delivery_window',window)
            if failure_key:store.set_state(failure_key,{'notice_id':notice['notice_id'],'state':'sending'})
            result=send_owner_card(owner_id=owner_id,card=card,runner=runner)
            if pair_identity:store.finish_notice_pair(pair_identity,notice['notice_id'],attempt['attempt_id'],result['state'])
            if semantic and result['state']=='failed':
                window['count']-=1;store.set_state('owner_review_delivery_window',window)
            if failure_key:store.set_state(failure_key,{'notice_id':notice['notice_id'],'state':result['state']} if result['state'] in {'delivered','delivery_unknown'} else None)
        except (ValueError,OSError):result={'state':'cancelled','message_id':None,'reason':'stale_review'}
        store.finish_delivery(attempt['attempt_id'],result);results.append(result)
    return {'processed':len(results),'results':results}
