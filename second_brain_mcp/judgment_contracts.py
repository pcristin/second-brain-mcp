"""Typed wire contracts for bounded Jev judgments (scores are not accuracy)."""
STRING = {'type': 'string'}
BOOL = {'type': 'boolean'}
SCORE = {'type': 'number', 'minimum': 0, 'maximum': 1}
HASH = {'type': 'string', 'pattern': '^[0-9a-f]{64}$'}
OPTIONAL_HASH = {'type': 'string', 'pattern': '^([0-9a-f]{64})?$'}
PATH = {'type': 'string', 'minLength': 1, 'maxLength': 512}


def obj(properties, required=None):
    return {'type': 'object', 'properties': properties,
            'required': list(properties) if required is None else required,
            'additionalProperties': False}


def array(items, maximum=None):
    return {'type': 'array', 'items': items, **({'maxItems': maximum} if maximum is not None else {})}


def enum(*values):
    return {'type': 'string', 'enum': list(values)}


def decision(choices):
    return obj({'judgment': enum(*choices), 'confidence': SCORE, 'selected_probability': SCORE})


def verification_item(base, choices, *, source=False):
    unchecked = obj({**base, 'judgment': enum('unchecked'), 'usable': {'type':'boolean','enum':[False]}})
    if source:
        unchecked['properties']['content_sha256'] = HASH
    checked = obj({**base, **decision(choices)['properties'], 'usable': BOOL,
                   **({'content_sha256': HASH} if source else {})})
    if 'citation_paths' in base:
        checked['properties']['citation_applicability'] = obj({
            **decision(['relevant','historical','irrelevant','unclear'])['properties'], 'usable': BOOL})
    return {'anyOf': [unchecked, checked]}


VERIFICATION_OUTPUT_SCHEMA = obj({
    'status': enum('disabled', 'unavailable', 'pending', 'unchecked', 'verified', 'partial'),
    'sources': array(verification_item({'path': PATH}, ['relevant','historical','irrelevant','unclear'], source=True), 8),
    'claims': array(verification_item({'text': STRING, 'citation_paths': array(PATH,8)},
                                    ['supported','contradicted','insufficient']),6),
    'warnings': array(STRING),
    'coverage': obj({'requested_sources': {'type':'integer','minimum':0,'maximum':8},
                     'examined_sources': {'type':'integer','minimum':0,'maximum':8}, 'complete':BOOL}),
    'cache_hit': BOOL, 'model': STRING, 'policy_version': STRING, 'request_sha256': OPTIONAL_HASH,
})
from .evidence_inspection_contracts import VERIFICATION_DIAGNOSTICS_SCHEMA
VERIFICATION_OUTPUT_SCHEMA['properties']['diagnostics'] = VERIFICATION_DIAGNOSTICS_SCHEMA

COMMON = {'sources': array(obj({'path': PATH, 'content_sha256': HASH}),6),
          'warnings': array(STRING), 'cache_hit': BOOL, 'request_sha256': OPTIONAL_HASH,
          'policy_version': STRING, 'model': STRING}


def workflow_schema(name):
    if name == 'assess_novelty':
        statuses = ['assessed','uncertain']
        choices = ['new_fact','refinement','state_change','repetition','mixed','unclear']
        checks = obj({'novelty': decision(choices), 'conflict': decision(['compatible','conflicting','unclear'])}, [])
        extra = {'novelty': enum('unknown',*choices[:-1]), 'canonical_promotion': {'type':'boolean','enum':[False]},
                 'comparison_scope': enum('supplied_sources_only')}
    elif name == 'verify_consolidation':
        statuses = ['assessed']
        checks = obj({**{prefix+str(i): decision(['preserved','lost','unclear'])
                        for prefix in ('facts_','qualifications_') for i in range(6)},
                      'disagreements': decision(['preserved','lost','unclear']),
                      'grounding': decision(['supported','unsupported','unclear'])}, [])
        extra = {'safe_to_apply': BOOL, 'failed_checks': array(STRING,14), 'draft_sha256': HASH,
                 'source_retention_required': {'type':'boolean','enum':[True]}}
    else:
        statuses = ['resolved','ambiguous']
        checks = obj({'entity_'+str(i):decision(['same','different','unclear']) for i in range(6)}, [])
        extra = {'resolved_path': {'type':'string','maxLength':512}, 'aliases_persisted': {'type':'boolean','enum':[False]}}
    return obj({**COMMON, 'status':enum('disabled','unavailable',*statuses), 'checks': checks, **extra})


WORKFLOW_OUTPUT_SCHEMAS = {name:workflow_schema(name) for name in
                           ('assess_novelty','verify_consolidation','resolve_entity')}


def extended_verification(extra):
    return obj({**VERIFICATION_OUTPUT_SCHEMA['properties'], **extra},
               VERIFICATION_OUTPUT_SCHEMA['required']+list(extra))


JEV_ANSWER_SCHEMA = extended_verification({
    'attempts':array(obj({'status':VERIFICATION_OUTPUT_SCHEMA['properties']['status'],
                           'request_sha256':OPTIONAL_HASH}),2)})
LUNA_ANSWER_SCHEMA = obj({
    'model':enum('gpt-6-luna'), 'policy_version':STRING,
    'status':enum('verified','partial','unavailable'),
    'coverage':VERIFICATION_OUTPUT_SCHEMA['properties']['coverage'],
    'request_sha256':OPTIONAL_HASH, 'cache_hit':{'type':'boolean','enum':[False]},
    'warnings':array(STRING),
    'sources':array(obj({'path':PATH,'content_sha256':HASH}),8),
    'claims':array(obj({'text':STRING,'citation_paths':array(PATH,8),
                        'judgment':enum('supported'), 'usable':{'type':'boolean','enum':[True]}}),1),
})
LOCAL_ANSWER_SCHEMA = obj({
    'model':STRING, 'policy_version':STRING, 'status':enum('quote_matched'),
    'coverage':obj({'requested_sources':{'type':'integer','minimum':1,'maximum':13},
                    'examined_sources':{'type':'integer','enum':[1]},
                    'complete':{'type':'boolean','enum':[False]}}),
    'request_sha256':HASH, 'cache_hit':{'type':'boolean','enum':[False]},
    'warnings':array(STRING), 'sources':array(obj({'path':PATH,'content_sha256':HASH}),1),
    'claims':array({},0),
})
ANSWER_VERIFICATION_SCHEMA={'anyOf':[JEV_ANSWER_SCHEMA,LUNA_ANSWER_SCHEMA,LOCAL_ANSWER_SCHEMA]}
NOVELTY_GUIDANCE_SCHEMA = obj({'tool':enum('assess_novelty'), 'source_path':PATH,
    'exclude_comparison_paths':array(PATH), 'comparison_selection':STRING,
    'orchestration':enum('caller_driven'), 'automatic':{'type':'boolean','enum':[False]}})
