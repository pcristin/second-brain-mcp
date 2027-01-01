"""Bounded resumable advancement of derived current-project verification."""
import time
from .project_state import claim_outcomes, POLICY
from .project_state_reuse import reuse_identity
from .project_state_store import ProjectStateStore
from .project_briefing import briefing_document_paths
from .project_catalog import load_project_catalog
from .project_full_context import project_snapshot, verify as verify_full, STRATEGY
from .read_verification import enabled, verify, MAX_SOURCES
from .project_state_failures import failure_record, select_task, terminal_claims


def _invalidate(vault, store, key, record, reason, refreshed, *, can_refresh=False):
    if not store.finish(key, record, {'status': 'stale', 'reason': reason}):
        return
    # Refresh an already requested large-project scope once per invocation. A
    # shrinking project uses its normal synchronous verifier on the next read.
    if can_refresh and record['project'] and 'scope_as_of' in record and key not in refreshed:
        refreshed.add(key)
        vault.project_briefing(record['project'], since=record['since'],
                               as_of=record['scope_as_of'], limit=record['limit'])


def advance(vault, *, max_batches=4):
    if not 1 <= max_batches <= 128:
        raise ValueError('invalid_project_state_batch_limit')
    from .verification_context import VerificationContext
    context = VerificationContext.from_source(vault)
    if not enabled(context):
        return {'processed': 0, 'reason': 'verification_disabled'}
    store = ProjectStateStore(context.root)
    processed = 0
    started = time.monotonic()
    refreshed = set()
    while processed < max_batches and time.monotonic() - started < 90:
        leased = store.lease()
        if not leased: break
        key, record = leased
        scope = {**record, 'as_of': record.get('scope_as_of', record['as_of'])}
        if record.get('reuse_identity') and record['reuse_identity'] != reuse_identity(POLICY, scope, context.config):
            _invalidate(vault, store, key, record, 'project_verification_context_changed', refreshed)
            continue
        if record.get('recheck_at') and time.time() >= record['recheck_at']:
            store.finish(key, record, {'status': 'stale', 'reason': 'project_time_boundary'})
            continue
        if record['project']:
            _, sources, _, truncated, warnings = vault.briefing.documents()
            definitions = [d for d in sources if d['metadata'].get('type', '').casefold() == 'project']
            selected = next((d for d in definitions if d['path'] == record['project']), None)
            catalog = load_project_catalog(context.root)
            members = briefing_document_paths(selected, definitions, sources, catalog=catalog)[0] if selected else []
            if (truncated or any(w.startswith('document_unreadable:') for w in warnings)
                    or {d['path'] for d in members} != set(record['paths'])):
                _invalidate(vault, store, key, record, 'project_membership_changed', refreshed,
                            can_refresh=not truncated and not warnings and len(members) > MAX_SOURCES)
                continue
        generation, documents, warnings = project_snapshot(context, record['paths'], record.get('strategy'))
        if warnings or {d['path']: d['sha256'] for d in documents} != record['hashes']:
            _invalidate(vault, store, key, record, 'project_sources_changed', refreshed,
                        can_refresh=len(record['paths']) > MAX_SOURCES)
            continue
        outcomes = claim_outcomes(record)
        # An unusable checked result already makes this claim permanently unusable.
        # Spending more batches cannot overturn uncertainty from an earlier batch.
        rejected = {i for i, (decision, _, _) in enumerate(outcomes)
                    if decision['judgment'] != 'unchecked' and not decision['usable']}
        # Give every eligible claim an initial check before finishing an earlier
        # large claim. Afterwards retain depth-first completion, so a long plan
        # does not delay the first usable answer until every claim finishes.
        task, idle = select_task(record, rejected, time.time())
        if task is None:
            store.finish(key, record, idle)
            continue
        request = dict(query=record['query'], as_of=record['as_of'],
                       expected_evidence=(generation, {p: record['hashes'][p] for p in task['paths']}),
                       evidence_paths=task['paths'], claims=[record['claims'][task['claim']]])
        result = (verify_full(context, **request) if record.get('strategy') == STRATEGY
                  else verify(context, **request, project_batch=True))
        processed += 1
        checked = (result['coverage']['complete'] and len(result['claims']) == 1
                   and result['claims'][0]['judgment'] != 'unchecked'
                   and all(s.get('content_sha256') == record['hashes'].get(s['path']) for s in result['sources']))
        if not checked and result['warnings'] == ['provider_invalid_answer']:
            attempts = task.get('failure', {}).get('attempts', 0) + 1
            task['failure'] = failure_record(record, attempts)
            changes = {'tasks': record['tasks'], 'status': 'pending', 'not_before': 0,
                       'attempts': 0, 'reason': ''}
        elif not checked:
            attempts = record['attempts'] + 1
            changes = {'attempts': attempts, 'status': 'blocked' if attempts >= 5 else 'retry_wait',
                       'not_before': time.time() + min(900, 60 * 2**(attempts-1)),
                       'reason': (result['warnings'] or ['verification_incomplete'])[0]}
        else:
            task.pop('failure', None)
            task.update(result=result, checked_as_of=record['as_of'], result_expires=record['expires'])
            failed_claims = terminal_claims(record)
            terminal = all(d['judgment'] != 'unchecked' or i in failed_claims
                           for i, (d, _, _) in enumerate(claim_outcomes(record)))
            changes = {'tasks': record['tasks'], 'status': 'complete' if terminal else 'pending', 'reason': '', 'attempts': 0,
                       'not_before': 0}
        store.finish(key, record, changes)
    return {'processed': processed}
