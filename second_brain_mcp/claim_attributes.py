"""Attribute-local evidence experiment. Never produces production verification.

Literal coverage can be checked mechanically; faithful decomposition, materiality
and entailment remain model judgments requiring independent evaluation.
"""
import json
from . import reasoning_verifier as base
from . import source_relationships as previous
from .assertion_verification import digest

PROTOCOL = 'claim-attributes-v1'
ATTRIBUTES = ['identity','property','value','modality','time','conditions','quantifier']
INSTRUCTIONS = '''First identify the assertions REQUIRED by the exact claim.
Return ordered parts whose claim_span strings concatenate to the entire original
claim verbatim, including punctuation/whitespace. Use as few parts as possible:
split a conjunction only into independently required assertions. Never split a
disjunction, conditional, negation or quantified statement into separate conjuncts.
Each assertion must be self-contained and inherit every shared scope, condition,
time, modality and quantifier. claim_fidelity is uncertain if this cannot be done
faithfully. Do not weaken a claim to make it provable; do not add runtime demands
to a claim about a recorded policy or contract. A policy does not prove compliance.

For EVERY source return exactly one link to EVERY part, including irrelevant
sources. Use all complete source bodies and cross-source bindings. Each link says
which attributes it concerns: identity, property, value, modality, time, conditions,
quantifier. supports must establish that entire part; conflicts must establish an
incompatible assertion at its relevant scope/time. Partial evidence is context,
not support. Unknown applicability of potentially conflicting evidence is unresolved,
not context. Established different scope/time is excluded with quoted evidence;
merely newer is not exclusion. A source may establish a part with explicit bindings
from other sources, but cannot borrow a proposition it never states. Cross-source
bindings/exclusions need quotations from their actual source, as well as its own.

Record each unresolved detail in uncertainties with its attribute, issue, bearing,
explanation and exact source quotes. bearing=material if resolving it could change
whether THIS part is supported or contradicted; unknown if that relevance is
unclear. These block the part. bearing=nonmaterial only if an explicit distinction
establishes that the missing detail cannot change this part's conclusion. Explain
that distinction, citing the evidence that makes it defensible. Do not mark an
unknown identity, currentness, population, exception or mechanism nonmaterial when
the part depends on it. An unknown runtime outcome can be nonmaterial to an explicit
requirement, but a requirement does not resolve uncertainty about actual outcomes.
An unresolved link needs at least one material or unknown uncertainty.

context/irrelevant/excluded are not loopholes: retain all potentially material
uncertainty on those links too. If no support exists for a required part, it remains
unsupported even when all uncertainties are nonmaterial. Do not return confidence
scores or a whole-claim verdict; a deterministic reducer will compute that verdict.
Keep each explanation short and quotes brief but exact. For a wholly irrelevant
source use empty attributes, quotes and uncertainties, with explanation "Unrelated."
'''


def schema(inventory):
    text={'type':'string'}
    attr={'type':'string','enum':ATTRIBUTES}
    quotes={'type':'array','items':base._object({
        'source_id':{'type':'string','enum':inventory},'text':text})}
    uncertainty=base._object({'attribute':attr,'issue':text,
        'bearing':{'type':'string','enum':['material','nonmaterial','unknown']},
        'explanation':text,'quotes':quotes})
    link=base._object({'part_id':text,
        'relationship':{'type':'string','enum':previous.LABELS},
        'attributes':{'type':'array','items':attr},'explanation':text,
        'quotes':quotes,'uncertainties':{'type':'array','items':uncertainty}})
    return base._object({
        'claim_fidelity':{'type':'string','enum':['faithful','uncertain']},
        'claim_explanation':text,
        'parts':{'type':'array','minItems':1,'maxItems':12,'items':base._object({
            'id':text,'claim_span':text,'assertion':text,'attribute':text})},
        'considered_source_ids':{'type':'array','items':{'type':'string','enum':inventory},
                                 'minItems':len(inventory),'maxItems':len(inventory)},
        'sources':{'type':'array','minItems':len(inventory),'maxItems':len(inventory),
                   'items':base._object({'id':{'type':'string','enum':inventory},
                                        'links':{'type':'array','items':link}})}})


def build_request(case, arm):
    if arm not in {'baseline','attributes'} or case.get('kind')!='claim':
        raise ValueError('invalid_arm_or_case')
    original=base.build_request(case)
    ids=[d['id'] for d in case['documents']]
    payload=original['payload']
    state=json.loads(payload['input']);state['target_source_ids']=ids
    payload['input']=json.dumps(state,ensure_ascii=False,sort_keys=True)
    payload['instructions']=previous.COMMON+(INSTRUCTIONS if arm=='attributes' else previous.BASELINE)
    payload['text']['format']['name']='claim_attributes'
    payload['text']['format']['schema']=(schema(ids) if arm=='attributes'
        else previous.schema(ids,ids,'baseline'))
    value={'protocol':PROTOCOL,'case':original['case'],'arm':arm,'payload':payload}
    return value|{'id':digest(value)}


def _ids(values, required):
    if (not isinstance(values,list) or any(not isinstance(v,str) for v in values)
            or len(values)!=len(set(values)) or set(values)!=set(required)):
        raise ValueError('incomplete_or_duplicate_coverage')


def _quote_ids(quotes, sources):
    return previous._quotes(quotes,sources)


def _verdict(labels):
    return ('contradicted' if 'conflicts' in labels else 'insufficient'
            if 'unresolved' in labels else 'supported' if 'supports' in labels else 'insufficient')


def _link(link, parts, sources, own):
    base._keys(link,('part_id','relationship','attributes','explanation','quotes','uncertainties'))
    if link['part_id'] not in parts or link['relationship'] not in previous.LABELS:
        raise ValueError('invalid_link')
    base._text(link['explanation'],3000)
    attrs=link['attributes']
    if (not isinstance(attrs,list) or len(attrs)!=len(set(attrs)) or not set(attrs)<=set(ATTRIBUTES)):
        raise ValueError('invalid_attributes')
    quote_ids=_quote_ids(link['quotes'],sources)
    if link['relationship']!='irrelevant' and (not attrs or own not in quote_ids):
        raise ValueError('unanchored_relationship')
    uncertainties=link['uncertainties']
    if not isinstance(uncertainties,list):raise ValueError('invalid_uncertainties')
    blocking=False
    for item in uncertainties:
        base._keys(item,('attribute','issue','bearing','explanation','quotes'))
        if item['attribute'] not in ATTRIBUTES or item['bearing'] not in {'material','nonmaterial','unknown'}:
            raise ValueError('invalid_uncertainty')
        base._text(item['issue'],3000);base._text(item['explanation'],3000)
        if not _quote_ids(item['quotes'],sources):raise ValueError('unanchored_uncertainty')
        blocking |= item['bearing']!='nonmaterial'
    if link['relationship']=='unresolved' and not blocking:
        raise ValueError('unexplained_unresolved')
    # Even a nominal support/conflict/exclusion cannot bypass its own uncertainty.
    return link|{'effective_relationship':'unresolved' if blocking else link['relationship']}


def assess(request, receipt):
    result={'contract_valid':False,'production_eligible':False,'judgment':None,
            'parts':[],'sources':[],'coverage':{'complete':False,'sources':0,'source_part_pairs':0}}
    try:
        if (build_request(request['case'],request['arm'])!=request
                or receipt['request_sha256']!=request['id']):
            raise ValueError('input_changed')
        body=base.decode_response(receipt['result'],request['payload']['model'])
        sources={d['id']:d for d in request['case']['documents']}
        _ids(body['considered_source_ids'],sources)
        if request['arm']=='baseline':
            base._keys(body,('considered_source_ids','relationships'))
            rows=body['relationships'];_ids([r['id'] for r in rows],sources)
            for row in rows:
                base._keys(row,('id','relationship','explanation','quotes'))
                if row['relationship'] not in previous.LABELS:raise ValueError('invalid_relationship')
                base._text(row['explanation'],3000)
                quoted=_quote_ids(row['quotes'],sources)
                if row['relationship']!='irrelevant' and row['id'] not in quoted:
                    raise ValueError('missing_own_quote')
            result.update(contract_valid=True,sources=rows,
                judgment=_verdict({r['relationship'] for r in rows}),
                coverage={'complete':True,'sources':len(sources),'source_part_pairs':len(rows)})
            return result
        base._keys(body,('claim_fidelity','claim_explanation','parts','considered_source_ids','sources'))
        if body['claim_fidelity'] not in {'faithful','uncertain'}:raise ValueError('invalid_fidelity')
        base._text(body['claim_explanation'],3000)
        parts=body['parts']
        if not isinstance(parts,list) or not 1<=len(parts)<=12:raise ValueError('invalid_parts')
        for part in parts:
            base._keys(part,('id','claim_span','assertion','attribute'))
            for value in part.values():base._text(value,12000)
        ids=[p['id'] for p in parts];_ids(ids,ids)
        if ''.join(p['claim_span'] for p in parts)!=request['case']['claim']:
            raise ValueError('claim_not_fully_preserved')
        rows=body['sources'];_ids([r['id'] for r in rows],sources)
        validated=[]
        for row in rows:
            base._keys(row,('id','links'));_ids([l['part_id'] for l in row['links']],ids)
            validated.append({'id':row['id'],
                'links':[_link(l,ids,sources,row['id']) for l in row['links']]})
        judgments=[]
        for part in parts:
            labels={l['effective_relationship'] for row in validated for l in row['links']
                    if l['part_id']==part['id']}
            judgments.append(part|{'judgment':_verdict(labels)})
        statuses={p['judgment'] for p in judgments}
        verdict=('insufficient' if body['claim_fidelity']!='faithful' else
                 'contradicted' if 'contradicted' in statuses else
                 'supported' if statuses=={'supported'} else 'insufficient')
        result.update(contract_valid=True,judgment=verdict,parts=judgments,sources=validated,
            claim_fidelity=body['claim_fidelity'],claim_explanation=body['claim_explanation'],
            coverage={'complete':True,'sources':len(rows),'source_part_pairs':len(rows)*len(parts)})
    except (ValueError,KeyError,TypeError,AttributeError):
        result['failure']='invalid_attribute_receipt'
    return result
