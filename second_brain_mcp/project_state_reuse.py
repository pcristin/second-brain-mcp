"""Reuse exact completed batches, never unchecked coverage or renewed lifetimes."""
from copy import deepcopy
from .project_catalog import canonical_json, sha256
from .project_state_plan import plan_claim_batches
from .project_state_time import current_window
from .temporal_selection import parse_temporal_timestamp


def reuse_identity(policy, scope, config):
    from .project_full_context import strategy
    return sha256(canonical_json({'policy': policy, 'model': config.model, 'strategy': strategy(config),
        'credential': config.credential_fingerprint,
        **{key: scope[key] for key in ('project', 'query', 'as_of', 'since')}}).encode())


def _reusable(task, old, record, documents, now):
    failure = task.get('failure', {})
    expiry = task.get('result_expires', 0) if task.get('result') else failure.get('expires', 0)
    if (expiry <= now
            or any(path not in documents or old['hashes'].get(path) != record['hashes'].get(path)
                   for path in task['paths'])):
        return False
    checked = parse_temporal_timestamp(task['checked_as_of'] if task.get('result')
                                       else failure['as_of'], field='as_of')
    target = parse_temporal_timestamp(record['as_of'], field='as_of')
    if record['scope_as_of']:
        return checked == target
    batch = [documents[path] for path in task['paths']]
    return current_window(batch, checked)[0] == current_window(batch, target)[0]


def reuse_progress(old, record, documents, now):
    """Called under the store transaction; a replacement also revokes old leases."""
    from .project_full_context import STRATEGY
    if (old is None or not record.get('reuse_identity')
            or old.get('reuse_identity') != record['reuse_identity']
            or old['expires'] <= now or record['reason']):
        return record
    if record.get('strategy') == STRATEGY:
        # New context requires a new whole-project judgment. Preserve provider
        # backoff across source churn, but never mix old and new contexts.
        if old['attempts']:
            record.update(attempts=old['attempts'], not_before=old['not_before'],
                          status=old['status'] if old['status'] in {'blocked','retry_wait'} else 'retry_wait',
                          reason=old['reason'])
        for task in record['tasks']:
            claim = record['claims'][task['claim']]
            failures = [t['failure'] for t in old['tasks'] if t.get('failure')
                        and old['claims'][t['claim']] == claim]
            if failures:
                task['failure'] = deepcopy(max(failures, key=lambda f:f['attempts']))
                record['expires'] = min(record['expires'], task['failure']['expires'])
        return record
    by_path = {doc['path']: doc for doc in documents}
    tasks = []
    for index, claim in enumerate(record['claims']):
        if str(index) in record['claim_errors']:
            continue
        retained = []
        matches = [i for i, previous in enumerate(old['claims']) if previous == claim]
        for task in old['tasks']:
            if (len(matches) == 1 and task['claim'] == matches[0]
                    and _reusable(task, old, record, by_path, now)):
                retained.append({**deepcopy(task), 'claim': index})
        covered = {path for task in retained for path in task['paths']}
        remaining = [doc for doc in documents
                     if doc['path'] not in covered or doc['path'] in claim['citation_paths']]
        if set(record['paths']) - covered:
            pending, reason = plan_claim_batches(remaining, claim, record['query'],
                record['as_of'], record['model'], index)
            if reason:
                # Original full plan already passed bounds. Fall back conservatively.
                tasks.extend(t for t in record['tasks'] if t['claim'] == index)
                continue
            retained.extend(pending)
        tasks.extend(retained)
    value = {**record, 'tasks': tasks}
    # Churn must not bypass provider backoff or a terminal provider failure.
    if old['attempts']:
        value.update(attempts=old['attempts'], not_before=old['not_before'],
                     status=old['status'] if old['status'] in {'blocked', 'retry_wait'} else 'retry_wait',
                     reason=old['reason'])
    expiries = [task['result_expires'] if task.get('result') else task['failure']['expires']
               for task in tasks if task.get('result') or task.get('failure')]
    if expiries:
        value['expires'] = min(value['expires'], *expiries)
    return value
