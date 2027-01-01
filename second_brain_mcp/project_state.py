"""Persisted per-claim verification over the entire project counterevidence set."""
from datetime import datetime, timezone
import sqlite3
from .project_catalog import canonical_json, sha256
from .project_state_store import ProjectStateStore, PREFIX
from .project_state_time import current_window
from .project_state_plan import plan_batches
from .project_full_context import strategy, plan as full_plan, project_snapshot, STRATEGY
from .project_state_reuse import reuse_identity
from .temporal_selection import normalize_temporal_timestamp, parse_temporal_timestamp
from .read_verification import empty_response, MAX_SOURCES, POLICY as READ_POLICY
from .verification_inspection import project_diagnostics
from .project_state_failures import MAX_ATTEMPTS

POLICY = 'project-state-v5:' + READ_POLICY


def claim_outcomes(record):
    outcomes = []
    for index, claim in enumerate(record['claims']):
        tasks = [task for task in record['tasks'] if task['claim'] == index]
        results = [task['result'] for task in tasks if task.get('result')]
        rejected = next((r['claims'][0] for r in results if not r['claims'][0]['usable']), None)
        examined = {source['path'] for result in results for source in result['sources']
                    if source.get('content_sha256') == record['hashes'].get(source['path'])}
        usable = bool(tasks) and len(results) == len(tasks) and not rejected and examined == set(record['paths']) and record['status'] != 'stale'
        if rejected:
            decision = {**claim, **{k: rejected[k] for k in ('judgment', 'confidence', 'selected_probability', 'citation_applicability')}, 'usable': False}
        elif usable:
            decision = {**claim, 'judgment': 'supported', 'usable': True,
                        'confidence': min(r['claims'][0]['confidence'] for r in results),
                        'selected_probability': min(r['claims'][0]['selected_probability'] for r in results),
                        'citation_applicability': {'judgment': 'relevant', 'usable': True,
                            'confidence': min(r['claims'][0]['citation_applicability']['confidence'] for r in results),
                            'selected_probability': min(r['claims'][0]['citation_applicability']['selected_probability'] for r in results)}}
        else:
            decision = {**claim, 'judgment': 'unchecked', 'usable': False}
        applicability = rejected.get('citation_applicability', {}) if rejected else {}
        citation_reason = ('claim_citation_' + (
            applicability['judgment'] if applicability.get('judgment') in {'historical', 'irrelevant'} else 'uncertain')
            if applicability and not applicability.get('usable') else '')
        failures = [task['failure'] for task in tasks if task.get('failure')]
        failure_reason = ('claim_provider_invalid_answer' if any(f['attempts'] >= MAX_ATTEMPTS for f in failures)
                          else 'claim_provider_retry_wait' if failures else '')
        reason = ('verified' if usable else record.get('claim_errors', {}).get(str(index)) or
                  ('claim_' + rejected['judgment'] if rejected and rejected['judgment'] != 'supported' else
                   citation_reason or 'claim_support_uncertain' if rejected else
                   failure_reason or record.get('reason') or 'verification_pending'))
        outcomes.append((decision, examined, reason))
    return outcomes


def projection(record, paths):
    outcomes = claim_outcomes(record)
    results = [task['result'] for task in record['tasks'] if task.get('result')]
    # Wire source details stay bounded; progress reports total corpus coverage.
    available = {s['path']: s for r in results for s in r['sources'] if s.get('content_sha256')}
    positive = list(dict.fromkeys(p for claim in record['claims'] for p in claim['citation_paths']))
    shown = list(dict.fromkeys([*positive, *paths]))[:MAX_SOURCES]
    sources = [available.get(p, {'path': p, 'judgment': 'unchecked', 'usable': False}) for p in shown]
    examined = set.intersection(*(item[1] for item in outcomes)) if outcomes else set()
    complete = len(examined) == len(paths)
    warnings = [] if complete else ['briefing_counterevidence_incomplete']
    if record.get('reason'): warnings.append(record['reason'])
    return {'status': 'verified' if outcomes and all(o[0]['usable'] for o in outcomes) else 'partial',
            'diagnostics': project_diagnostics(record, outcomes),
            'sources': sources, 'claims': [o[0] for o in outcomes], 'warnings': warnings,
            'coverage': {'requested_sources': len(paths), 'examined_sources': len(examined), 'complete': complete},
            'cache_hit': bool(results), 'model': record['model'],
            'policy_version': POLICY + (':'+STRATEGY if record.get('strategy') == STRATEGY else ''),
            'request_sha256': record['fingerprint'], 'verified_as_of': record['as_of'],
            'progress': {'state': record['status'], 'completed_batches': len(results),
                         'total_batches': len(record['tasks']),
                         'claims': [{'text': o[0]['text'], 'reason': o[2],
                                     'examined_sources': len(o[1]), 'required_sources': len(paths)} for o in outcomes]}}


def indexed_verification(vault, *, query, as_of, claims, paths, project='', limit=10, since='', expected_generation=None, evaluation_as_of=''):
    from .verification_context import VerificationContext
    context = VerificationContext.from_source(vault)
    scope_as_of = normalize_temporal_timestamp(as_of, field='as_of') if as_of else ''
    as_of = normalize_temporal_timestamp(evaluation_as_of or as_of or datetime.now(timezone.utc).isoformat(), field='as_of')
    selected_strategy = strategy(context.config)
    generation, documents, warnings = project_snapshot(context, paths, selected_strategy)
    hashes = {doc['path']: doc['sha256'] for doc in documents}
    reason = ''
    if expected_generation is not None and generation != expected_generation:
        reason = 'briefing_source_changed'
    elif warnings or len(hashes) != len(paths):
        reason = (warnings[0] if warnings and warnings[0].startswith('full_context_')
                  else 'project_evidence_unavailable:' + ','.join(warnings))
    planner = full_plan if selected_strategy == STRATEGY else plan_batches
    tasks, claim_errors = planner(documents, claims, query, as_of, context.config.model) if not reason else ([], {})
    window, recheck_at = ([], None) if scope_as_of else current_window(documents, parse_temporal_timestamp(as_of, field='as_of'))
    identity = {'policy': POLICY, 'strategy': selected_strategy, 'query': query, 'as_of': scope_as_of, 'window': window, 'claims': claims,
                'paths': paths, 'hashes': hashes, 'model': context.config.model,
                'credential': context.config.credential_fingerprint, 'reason': reason, 'claim_errors': claim_errors}
    fingerprint = sha256(canonical_json(identity).encode())
    scope = {'project': project, 'query': query, 'as_of': scope_as_of, 'limit': limit, 'since': since}
    key = PREFIX + sha256(canonical_json(scope).encode())
    record = {**scope, 'strategy': selected_strategy, 'as_of': as_of, 'scope_as_of': scope_as_of,
              'reuse_identity': reuse_identity(POLICY, scope, context.config),
              'recheck_at': recheck_at, 'fingerprint': fingerprint, 'claims': claims, 'paths': paths,
              'hashes': hashes, 'tasks': tasks, 'claim_errors': claim_errors, 'model': context.config.model,
              'status': 'pending' if tasks else 'blocked', 'reason': reason}
    try:
        record = ProjectStateStore(context.root).remember(key, record, documents=documents)
    except (OSError, ValueError, sqlite3.Error):
        return empty_response(paths[:MAX_SOURCES], claims, 'unavailable', ['verification_storage_unavailable'], model=context.config.model)
    return projection(record, paths)
