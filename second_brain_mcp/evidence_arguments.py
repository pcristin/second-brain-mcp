"""Evaluation-only separation of affirmative support and potential counterevidence.

Span existence is checked locally. Whether it entails an argument remains a model
judgment; no output from this experiment grants production verification.
"""
import json
from copy import deepcopy
from . import claim_attributes as old
from . import reasoning_verifier as base
from . import source_relationships as previous
from . import source_spans
from .assertion_verification import digest

PROTOCOL = 'evidence-arguments-v1'
ARMS = ['materiality_quotes','materiality_spans','arguments_quotes','arguments_spans']
INSTRUCTIONS = '''First identify the assertions REQUIRED by the exact claim.
Return ordered parts whose claim_span strings concatenate to the entire original
claim verbatim including whitespace and punctuation. Use as few parts as possible.
Split only independently required conjuncts; never split a disjunction, conditional,
negation or quantifier into separate conjuncts. Each assertion inherits all shared
scope, time, modality, conditions and quantifiers. Mark claim_fidelity uncertain
if faithful decomposition cannot be established. Do not strengthen or weaken it.

For EVERY source return exactly one link to EVERY required part. Read every
complete source and all cross-source bindings. Independently judge two roles:
SUPPORT: established only if this source affirmatively establishes the entire part
at its asserted scope/time/modality, including explicit bindings from other sources.
It cannot borrow an assertion it never makes. incomplete for partial support;
none for no affirmative support. support_gaps name missing attributes needed to
use THIS source as affirmative proof. Such gaps disable only this source's support.
A compatible example need not establish a universal rule to coexist with a separate
explicit statement of that rule. Missing proof of P is not evidence of not-P.
CHALLENGE: conflict only for a grounded incompatible assertion with established
applicability to this part. State the incompatible counterclaim, preserving its
qualifications. possible for a grounded potentially incompatible assertion whose
identity, scope, time or other relevant dependency remains unresolved; name those
challenge_gaps. unknown if source meaning/bearing itself may conceal a material
alternative and cannot be resolved; state what is unclear in challenge_gaps. Both
possible and unknown block the part even if another source supports it. Do not
invent a challenge just because this source lacks affirmative proof. Conversely,
do not hide a potential challenge in support_gaps, context or irrelevant. A counter-
claim is evidence-based, never a hypothetical alternative invented from silence.
For challenge=none use empty counterclaim and challenge_gaps. For conflict/possible
counterclaim is mandatory. conflict with any unresolved challenge_gap is not a
settled refutation. possible/unknown require at least one challenge_gap.

background=context for partial/related evidence, irrelevant for unrelated, excluded
only for demonstrably separate scope/time or explicit supersession. Explain and
cite exclusion bindings. Merely newer is not exclusion. Unknown applicability of
potential opposing evidence is a challenge, not exclusion. A policy violation does
not revoke a policy; a policy does not prove compliance. Attribute names: identity,
property,value,modality,time,conditions,quantifier. Each gap identifies an attribute
and cites evidence. All nonirrelevant links need own-source evidence; cross-source
bindings also need their actual source. Preserve all qualifications and ambiguity.
Do not return confidence or whole-claim verdicts. Keep explanations short. A wholly
irrelevant link has support=none, challenge=none, counterclaim='', empty attributes,
quotes and both gap arrays, background=irrelevant, explanation='Unrelated.'.
'''


def schema(inventory, arm):
    result = old.schema(inventory)
    if arm.startswith('arguments'):
        text = {'type':'string'}
        attr = {'type':'string','enum':old.ATTRIBUTES}
        quotes = {'type':'array','items':base._object({
            'source_id':{'type':'string','enum':inventory},'text':text})}
        gap = base._object({'attribute':attr,'explanation':text,'quotes':quotes})
        result['properties']['sources']['items']['properties']['links']['items'] = base._object({
            'part_id':text,'support':{'type':'string','enum':['established','incomplete','none']},
            'challenge':{'type':'string','enum':['none','conflict','possible','unknown']},
            'counterclaim':text,'support_gaps':{'type':'array','items':gap},
            'challenge_gaps':{'type':'array','items':gap},
            'background':{'type':'string','enum':['context','irrelevant','excluded']},
            'attributes':{'type':'array','items':attr},'explanation':text,'quotes':quotes})
    if arm.endswith('spans'):
        def replace(node):
            if isinstance(node,dict):
                if set(node.get('properties',{})) == {'source_id','text'}:
                    node['properties']['span_id'] = node['properties'].pop('text')
                    node['required'] = ['source_id','span_id']
                for value in node.values():replace(value)
            elif isinstance(node,list):
                for value in node:replace(value)
        replace(result)
    return result


def build_request(case, arm):
    if arm not in ARMS or case.get('kind') != 'claim':
        raise ValueError('invalid_arm_or_case')
    original = base.build_request(case)
    payload = original['payload']
    state = json.loads(payload['input'])
    spans = source_spans.catalog(case['documents'])
    state['sources'] = source_spans.segmented(state['sources'],spans)
    ids = [d['id'] for d in case['documents']]
    state['target_source_ids'] = ids
    payload['input'] = json.dumps(state,ensure_ascii=False,sort_keys=True)
    common = previous.COMMON
    if arm.endswith('spans'):
        common = common.replace('Use short EXACT contiguous quotes attributed to their source IDs.',
            'Cite supplied segment IDs with source_id and span_id; never regenerate quotation text.')
    instructions = old.INSTRUCTIONS if arm.startswith('materiality') else INSTRUCTIONS
    payload['instructions'] = common + instructions + (
        '\nSources are losslessly partitioned into ordered segments. Read all segments. '
        + ('All quotes fields contain references {source_id,span_id}. The application resolves '
           'them to exact original text. Select every segment needed to ground the statement; '
           'never invent or transform an ID.' if arm.endswith('spans') else
           'All quotes fields contain {source_id,text}, with text an exact contiguous original '
           'source substring. Adjacent segments concatenate without added characters.'))
    payload['text']['format']['name'] = 'evidence_arguments'
    payload['text']['format']['schema'] = schema(ids,arm)
    value = {'protocol':PROTOCOL,'case':original['case'],'arm':arm,'payload':payload}
    return value | {'id':digest(value)}


def _link(link, parts, sources, own):
    base._keys(link,('part_id','support','challenge','counterclaim','support_gaps',
                    'challenge_gaps','background','attributes','explanation','quotes'))
    if (link['part_id'] not in parts or link['support'] not in {'established','incomplete','none'}
        or link['challenge'] not in {'none','conflict','possible','unknown'}
        or link['background'] not in {'context','irrelevant','excluded'}):
        raise ValueError('invalid_argument')
    base._text(link['explanation'],3000)
    attrs = link['attributes']
    if not isinstance(attrs,list) or len(attrs)!=len(set(attrs)) or not set(attrs)<=set(old.ATTRIBUTES):
        raise ValueError('invalid_attributes')
    quoted = previous._quotes(link['quotes'],sources)
    counter = link['counterclaim']
    if not isinstance(counter,str) or len(counter)>12000:raise ValueError('invalid_counterclaim')
    if link['challenge'] in {'conflict','possible'}:base._text(counter,12000)
    for field in ('support_gaps','challenge_gaps'):
        if not isinstance(link[field],list):raise ValueError('invalid_gaps')
        for gap in link[field]:
            base._keys(gap,('attribute','explanation','quotes'))
            if gap['attribute'] not in old.ATTRIBUTES:raise ValueError('invalid_gap_attribute')
            base._text(gap['explanation'],3000)
            if not previous._quotes(gap['quotes'],sources):raise ValueError('unanchored_gap')
    challenge = link['challenge']
    if challenge=='none' and (counter or link['challenge_gaps']):raise ValueError('hidden_challenge')
    if challenge in {'possible','unknown'} and not link['challenge_gaps']:
        raise ValueError('unexplained_challenge')
    active = link['support']!='none' or challenge!='none' or bool(link['support_gaps'])
    if (active or link['background']!='irrelevant') and (not attrs or own not in quoted):
        raise ValueError('unanchored_argument')
    effective = ('unresolved' if challenge in {'possible','unknown'} or link['challenge_gaps']
        else 'conflicts' if challenge=='conflict'
        else 'supports' if link['support']=='established' and not link['support_gaps']
        else 'context' if link['support']!='none' or link['support_gaps'] else link['background'])
    return link | {'effective_relationship':effective}


def _resolve(link, spans):
    link = deepcopy(link)
    anchors = []
    def walk(value):
        if isinstance(value,dict):
            for key,item in list(value.items()):
                if key=='quotes':
                    value[key],found = source_spans.resolve(item,spans)
                    anchors.extend(found)
                else:walk(item)
        elif isinstance(value,list):
            for item in value:walk(item)
    walk(link)
    return link, anchors


def assess(request, receipt):
    result = {'contract_valid':False,'production_eligible':False,'judgment':None,
              'parts':[],'sources':[],'coverage':{'complete':False,'sources':0,'source_part_pairs':0}}
    try:
        if build_request(request['case'],request['arm'])!=request or receipt['request_sha256']!=request['id']:
            raise ValueError('input_changed')
        body = base.decode_response(receipt['result'],request['payload']['model'])
        base._keys(body,('claim_fidelity','claim_explanation','parts','considered_source_ids','sources'))
        if body['claim_fidelity'] not in {'faithful','uncertain'}:raise ValueError('invalid_fidelity')
        base._text(body['claim_explanation'],3000)
        sources = {d['id']:d for d in request['case']['documents']}
        old._ids(body['considered_source_ids'],sources)
        parts = body['parts']
        if not isinstance(parts,list) or not 1<=len(parts)<=12:raise ValueError('invalid_parts')
        for part in parts:
            base._keys(part,('id','claim_span','assertion','attribute'))
            for value in part.values():base._text(value,12000)
        ids = [p['id'] for p in parts];old._ids(ids,ids)
        if ''.join(p['claim_span'] for p in parts)!=request['case']['claim']:
            raise ValueError('claim_not_fully_preserved')
        rows = body['sources'];old._ids([r['id'] for r in rows],sources)
        spans = source_spans.catalog(request['case']['documents'])
        validated = []
        for row in rows:
            base._keys(row,('id','links'));old._ids([l['part_id'] for l in row['links']],ids)
            links = []
            for link in row['links']:
                normalized,anchors = _resolve(link,spans) if request['arm'].endswith('spans') else (link,[])
                check = _link if request['arm'].startswith('arguments') else old._link
                links.append(check(normalized,ids,sources,row['id']) | {'anchors':anchors})
            validated.append({'id':row['id'],'links':links})
        judgments = [p | {'judgment':old._verdict({l['effective_relationship'] for row in validated
            for l in row['links'] if l['part_id']==p['id']})} for p in parts]
        statuses = {p['judgment'] for p in judgments}
        verdict = ('insufficient' if body['claim_fidelity']!='faithful' else
                   'contradicted' if 'contradicted' in statuses else
                   'supported' if statuses=={'supported'} else 'insufficient')
        result.update(contract_valid=True,judgment=verdict,parts=judgments,sources=validated,
            claim_fidelity=body['claim_fidelity'],claim_explanation=body['claim_explanation'],
            coverage={'complete':True,'sources':len(rows),'source_part_pairs':len(rows)*len(parts)})
    except (ValueError,KeyError,TypeError,AttributeError):
        result['failure'] = 'invalid_argument_receipt'
    return result
