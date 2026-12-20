"""Content-free semantic outcomes, separate from transport success counts."""
from .metrics import record_metric
import re

VALIDATION_DETAILS = frozenset({'response_contract', 'usage_contract', 'answer_contract',
    'probability_range', 'probability_mass', 'selected_choice', 'response_size', 'invalid_json'})


def validation_detail(error):
    """Allowlisted diagnostics only; exception details can contain private data."""
    detail = getattr(error, 'detail', '')
    if isinstance(detail, str) and detail in VALIDATION_DETAILS:
        return detail
    if isinstance(detail, str) and re.fullmatch(r'http_status_[1-5][0-9]{2}', detail):
        return 'http_status'
    return 'unknown'

JEV_TOOLS = {'consolidation_guard','assess_novelty','resolve_entity','verify_consolidation','verify_answer'}
STATUSES = {'unchecked','disabled','unavailable','pending','verified','partial','assessed','uncertain','resolved','ambiguous'}


def record_judgment(root, tool, result):
    judgment = result if tool in JEV_TOOLS else result.get('verification')
    if not isinstance(judgment,dict) or judgment.get('status') not in STATUSES:return
    if tool in ('answer_context','verify_answer') and not str(judgment.get('model','')).startswith('jev-'):return
    # Warning values must be fixed reason codes, never provider response text.
    from .jev_reason_codes import REASONS
    reasons=[r for r in judgment.get('warnings',[]) if r in REASONS]
    record_metric(root,'jev_judgment',tool=tool,status=judgment['status'],
                  cache_hit=judgment.get('cache_hit') is True, reasons='|'.join(reasons),
                  decision=('accepted' if judgment['safe_to_apply'] else 'withheld') if 'safe_to_apply' in judgment else '',
                  model=str(judgment.get('model',''))[:80])


def empty_summary():
    return {'total':0,'by_status':{},'by_tool':{},'by_reason':{},'by_decision':{},'cache_hits':0,
            'provider_evaluations':0,'provider_input_tokens':0,'by_provider_outcome':{},
            'by_validation_detail':{}}


def accumulate(summary,record):
    def count(key,value):
        if value:summary[key][value]=summary[key].get(value,0)+1
    if record.get('event')=='jev_provider':
        summary['provider_evaluations']+=1
        summary['provider_input_tokens']+=int(record.get('input_tokens') or 0)
        count('by_provider_outcome',record.get('outcome','unknown'))
        detail = record.get('validation_detail', '')
        if isinstance(detail, str) and detail in VALIDATION_DETAILS | {'http_status', 'unknown'}:
            count('by_validation_detail', detail)
    else:
        summary['total']+=1
        summary['cache_hits']+=record.get('cache_hit') is True
        count('by_status',record.get('status','unknown'))
        count('by_tool',record.get('tool','unknown'))
        count('by_decision',record.get('decision',''))
        for reason in set(str(record.get('reasons','')).split('|')):count('by_reason',reason)


def evaluate_provider(root,client,state,questions,model):
    from .typesafe_client import TypeSafeError, validate_result
    outcome='unavailable';usage=0;detail=''
    try:
        result=client.evaluate(state,questions)
        validate_result(result,questions,model)
        outcome='assessed';usage=result['usage']['input_tokens']
        return result
    except TypeSafeError as error:
        from .jev_reason_codes import REASONS
        reason='provider_'+error.code
        outcome=reason if reason in REASONS else 'unavailable'
        if error.code == 'invalid_response':
            detail = validation_detail(error)
        raise
    finally:
        record_metric(root,'jev_provider',outcome=outcome,input_tokens=usage,
                      usage_known=outcome=='assessed',validation_detail=detail)
