"""Additive inspection schemas; no acceptance rules are defined here."""


def obj(properties, required=None):
    return {'type': 'object', 'properties': properties, 'additionalProperties': False,
            'required': list(properties) if required is None else required}


def array(items, maximum=None):
    return {'type': 'array', 'items': items,
            **({'maxItems': maximum} if maximum is not None else {})}


STRING = {'type': 'string'}
HASH = {'type': 'string', 'pattern': '^[0-9a-f]{64}$'}
COUNT = {'type': 'integer', 'minimum': 0}
BOOL = {'type': 'boolean'}
SCORE = {'type': 'number', 'minimum': 0, 'maximum': 1}
PAGE_SPANS_SCHEMA = array(obj({
    'id': HASH, 'path': STRING, 'content_sha256': HASH,
    'start': COUNT, 'end': COUNT, 'text': STRING,
}))
APPLICABILITY = obj({
    'judgment': {'type': 'string', 'enum': ['relevant', 'historical', 'irrelevant', 'unclear']},
    'confidence': SCORE, 'selected_probability': SCORE, 'usable': BOOL,
})
BATCH = obj({
    'batch_index': COUNT, 'evidence_paths': array(STRING, 512),
    'request_sha256': {'type': 'string', 'pattern': '^([0-9a-f]{64})?$'},
    'judgment': {'type': 'string', 'enum': ['supported', 'contradicted', 'insufficient']},
    'confidence': SCORE, 'selected_probability': SCORE, 'citation_applicability': APPLICABILITY,
    'reasons': array(STRING),
}, ['batch_index', 'evidence_paths', 'request_sha256', 'judgment',
    'confidence', 'selected_probability', 'reasons'])
CLAIM_DIAGNOSTIC = obj({
    'claim_index': COUNT, 'reasons': array(STRING), 'warnings': array(STRING),
    'coverage': obj({'requested_sources': COUNT, 'examined_sources': COUNT, 'complete': BOOL}),
    'total_batches': COUNT, 'completed_batches': COUNT,
    'blocking_batches': array(BATCH, 20), 'blocking_batch_count': COUNT,
    'blocking_batches_truncated': BOOL,
})
CLAIM_DIAGNOSTIC['properties'].update({
    'processing_state': {'type': 'string', 'enum': [
        'pending', 'complete', 'stopped_after_rejection', 'retry_wait', 'blocked', 'stale']},
    'remaining_batches': COUNT,
    'failed_batches': array(obj({
        'batch_index': COUNT, 'evidence_paths': array(STRING, 512),
        'code': {'type': 'string', 'enum': ['provider_invalid_answer']},
        'attempts': {'type': 'integer', 'minimum': 1, 'maximum': 5},
        'not_before': {'type': 'number', 'minimum': 0},
        'as_of': STRING, 'expires': {'type': 'number', 'minimum': 0},
    }), 20),
    'failed_batch_count': COUNT,
    'failed_batches_truncated': BOOL,
})
VERIFICATION_DIAGNOSTICS_SCHEMA = obj({
    'attribution': {'type': 'string', 'enum': ['batch_only']},
    'thresholds': obj({'claim_confidence': SCORE, 'claim_probability': SCORE,
                       'citation_confidence': SCORE, 'citation_probability': SCORE}),
    'claims': array(CLAIM_DIAGNOSTIC, 6),
})

CAPTURE_EVIDENCE_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'required': ['path', 'content_sha256', 'payload_sha256', 'verified', 'commit', 'embedding_refresh'],
    'properties': {
        'path': {'type': 'string'},
        'content_sha256': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'},
        'payload_sha256': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'},
        'verified': {'type': 'boolean', 'enum': [False]},
        'commit': {'type': 'object'},
        'embedding_refresh': {},
    },
}
