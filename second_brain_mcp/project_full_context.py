"""Whole-project claim checks; source coverage is not source applicability."""
import os
import sqlite3
from .project_wire_evidence import compact_state, evidence_budget, measure, table_state
from .read_verification import (POLICY, MAX_REQUEST_BYTES, questions_for, snapshot, unchanged, enabled,
    empty_response, validate_inputs, _evaluate, _decision, SOURCE_CONFIDENCE_FLOOR,
    SOURCE_PROBABILITY_FLOOR)
from .triage_store import TriageStore
from .typesafe_client import validate_result, TypeSafeError
from .verification_context import VerificationContext
from .verification_inspection import with_read_diagnostics

MAX_DOCUMENTS = 512
MAX_BYTES = 1_100_000
STRATEGY = 'full-context-v3'


def strategy(config):
    return STRATEGY if (config.model == 'jev-1.14.0' and
        os.environ.get('SECOND_BRAIN_JEV_PROJECT_FULL_CONTEXT') == '1') else 'batched'


def project_snapshot(context, paths, selected_strategy):
    """Use the same whole-document bounds for planning, refresh and dispatch."""
    if selected_strategy != STRATEGY:
        return snapshot(context, paths, document_limit=MAX_REQUEST_BYTES)
    if len(paths) > MAX_DOCUMENTS:
        with context.read_snapshot() as generation:
            return generation, [], ['full_context_source_limit']
    # Bound the local working set before packing shared metadata. The actual
    # request, including questions, still has to fit MAX_BYTES.
    generation, documents, warnings = snapshot(
        context, paths, document_limit=MAX_BYTES, admit=evidence_budget(MAX_BYTES))
    if warnings == ['request_too_large']:
        return generation, [], ['full_context_request_too_large']
    return generation, documents, warnings


def request(documents, claim, query, as_of, model):
    paths = [d['path'] for d in documents]
    validate_inputs(query, claim['citation_paths'], [claim], as_of)
    if not documents or len(documents) > MAX_DOCUMENTS or len(set(paths)) != len(paths):
        raise ValueError('full_context_source_limit')
    if not set(claim['citation_paths']) <= set(paths):
        raise ValueError('claim_source_excluded')
    by_path = {d['path']:d for d in documents}
    documents = [by_path[p] for p in claim['citation_paths']] + [
        d for d in documents if d['path'] not in claim['citation_paths']]
    state = {'policy_version': POLICY, 'query': query.strip(),
             'requested_as_of': as_of, 'sources': documents, 'claims': [claim]}
    # These are the same acceptance questions as the bounded verifier. Source
    # display relevance is independent and is deliberately left unchecked.
    acceptance = questions_for([], [claim])
    questions = {k:acceptance[k] for k in ('claim_0','citation_0')}
    size, digest = measure(state, questions, model)
    if size > MAX_BYTES // 2:
        compact = compact_state(state, digest)
        packed_size, packed_digest = measure(compact, questions, model)
        if packed_size < size:
            state, size, digest = compact, packed_size, packed_digest
        if size > MAX_BYTES * 3 // 4:
            table = table_state(compact)
            table_size, table_digest = measure(table, questions, model)
            if table_size < size:
                state, size, digest = table, table_size, table_digest
    if size > MAX_BYTES:
        raise ValueError('full_context_request_too_large')
    return state, questions, digest


def plan(documents, claims, query, as_of, model):
    tasks, errors = [], {}
    for index, claim in enumerate(claims):
        try:
            request(documents, claim, query, as_of, model)
        except ValueError as error:
            errors[str(index)] = str(error)
            continue
        tasks.append({'claim':index, 'paths':[d['path'] for d in documents], 'result':None})
    return tasks, errors


def verify(vault, *, query, evidence_paths, claims, as_of, expected_evidence=None):
    context = VerificationContext.from_source(vault)
    def unavailable(reason, status='unavailable'):
        return empty_response(evidence_paths, claims, status, [reason], model=context.config.model)
    if not enabled(context) or strategy(context.config) != STRATEGY:
        return unavailable('verification_disabled', 'disabled')
    if len(claims) != 1 or len(evidence_paths) > MAX_DOCUMENTS:
        return unavailable('full_context_source_limit')
    generation, documents, warnings = project_snapshot(context, evidence_paths, STRATEGY)
    if warnings or len(documents) != len(evidence_paths):
        return unavailable('project_evidence_unavailable')
    if expected_evidence is not None and expected_evidence != (
            generation, {d['path']: d['sha256'] for d in documents}):
        return unavailable('source_changed')
    from .triage_evidence import sensitive_text
    if sensitive_text(query) or sensitive_text(claims[0]['text']):
        return unavailable('sensitive_request')
    try:
        state, questions, digest = request(documents, claims[0], query, as_of, context.config.model)
    except ValueError as error:
        return unavailable(str(error))
    try:
        raw, hit, failure = _evaluate(context, TriageStore(context.root), state, questions,
            'project_full_verify:'+STRATEGY+':'+digest, True, long_context=True)
    except (OSError, ValueError, sqlite3.Error):
        return unavailable('verification_storage_unavailable')
    if not raw:
        return unavailable(failure)
    try:
        validate_result(raw, questions, context.config.model)
    except TypeSafeError:
        return unavailable('invalid_cached_result')
    if not unchanged(context, generation, documents):
        return unavailable('source_changed')
    support = _decision(raw['answers']['claim_0'], 'supported')
    applicability = _decision(raw['answers']['citation_0'], 'relevant',
                              SOURCE_CONFIDENCE_FLOOR, SOURCE_PROBABILITY_FLOOR)
    decision = {**claims[0], **support, 'citation_applicability':applicability,
                'usable':support['usable'] and applicability['usable']}
    return with_read_diagnostics({'status':'verified' if decision['usable'] else 'partial',
        'sources':[{'path':d['path'], 'content_sha256':d['sha256'],
                    'judgment':'unchecked', 'usable':False} for d in documents],
        'claims':[decision], 'warnings':[], 'cache_hit':hit,
        'coverage':{'requested_sources':len(evidence_paths), 'examined_sources':len(documents), 'complete':True},
        'model':raw['model'], 'policy_version':POLICY, 'request_sha256':digest})
