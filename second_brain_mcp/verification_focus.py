"""Evaluation-only exact question bindings; original state and gates stay intact."""
from copy import deepcopy
from . import assertion_verification as assertions

POLICY='assertion-question-binding-evaluation-v6:jev-read-v3'


def bind_task(original, model):
    if original['id']!=assertions.digest({k:original[k] for k in ('state','questions')}|{'model':model}):
        raise ValueError('request_changed')
    if original.get('blocked') or original['phase'] not in ('framing','assertions'):
        return deepcopy(original)
    state=original['state'];questions=deepcopy(original['questions'])
    claim=state['claims'][0]['text'];comparison=state['comparison']
    units={}
    if original['phase']=='assertions':
        if not state['assertion_spans']:raise ValueError('empty_assertion_batch')
        path=state['target_path']
        targets=[d for d in state['sources'] if d['path']==path]
        if len(targets)!=1 or original['targets']!=[path]:raise ValueError('ambiguous_target')
        body=targets[0]['text']
        for span in state['assertion_spans']:
            if (type(span['id']) is not int or span['id'] in units or span['id']<0 or
                type(span['start']) is not int or type(span['end']) is not int or
                not 0<=span['start']<=span['end']<=len(body) or
                body[span['start']:span['end']]!=span['text']):
                raise ValueError('invalid_source_binding')
            units[span['id']]=span
        if set(questions)!={f'relation_{i}' for i in units}:raise ValueError('span_questions_mismatch')
    for key,q in questions.items():
        focus={'question':q['instructions'],'claim_text':claim,'comparison':deepcopy(comparison)}
        if units:
            focus.update(target_path=state['target_path'],target_span=deepcopy(units[int(key.split('_')[1])]))
        q['instructions']=focus
    return assertions.task(original,deepcopy(state),questions,original['phase'],model)


def bind_plan(original):
    if original['fingerprint']!=assertions.digest({k:v for k,v in original.items() if k!='fingerprint'}):
        raise ValueError('plan_changed')
    plan=deepcopy(original)
    plan['tasks']=[bind_task(t,plan['model']) for t in plan['tasks']]
    plan['policy']=POLICY
    plan['fingerprint']=assertions.digest({k:v for k,v in plan.items() if k!='fingerprint'})
    return plan
