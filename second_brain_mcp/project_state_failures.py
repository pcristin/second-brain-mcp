"""Bound malformed-response retries to their claim, never accept failed coverage."""
import math
import time

MAX_ATTEMPTS = 5


def failure_record(record, attempts):
    return {'code': 'provider_invalid_answer', 'attempts': attempts,
            'not_before': time.time() + min(900, 60 * 2**(attempts - 1)),
            'as_of': record['as_of'], 'expires': record['expires']}


def valid_failure(task, record):
    failure = task.get('failure')
    if failure is None:
        return 'failure' not in task
    if (task['result'] is not None or not isinstance(failure, dict)
            or set(failure) != {'code', 'attempts', 'not_before', 'as_of', 'expires'}
            or failure['code'] != 'provider_invalid_answer'
            or type(failure['attempts']) is not int or not 1 <= failure['attempts'] <= MAX_ATTEMPTS):
        return False
    for name in ('not_before', 'expires'):
        value = failure[name]
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            return False
    if failure['expires'] < record['expires'] or not isinstance(failure['as_of'], str):
        return False
    from .temporal_selection import parse_temporal_timestamp
    try:
        return parse_temporal_timestamp(failure['as_of'], field='as_of') is not None
    except (TypeError, ValueError):
        return False


def terminal_claims(record):
    return {task['claim'] for task in record['tasks']
            if task.get('failure', {}).get('attempts', 0) >= MAX_ATTEMPTS}


def select_task(record, rejected, now):
    """Keep a failed batch before its claim's later batches and respect cooldown."""
    rejected = rejected | terminal_claims(record)
    pending = [t for t in record['tasks'] if not t['result'] and t['claim'] not in rejected]
    paused = {t['claim'] for t in pending if t.get('failure', {}).get('not_before', 0) > now}
    ready = [t for t in pending if t['claim'] not in paused]
    started = {t['claim'] for t in record['tasks'] if t.get('result') or t.get('failure')}
    task = next((t for t in ready if t['claim'] not in started), ready[0] if ready else None)
    if task is not None:
        return task, None
    if pending:
        deadline = min(t['failure']['not_before'] for t in pending if t.get('failure'))
        return None, {'status': 'retry_wait', 'not_before': deadline,
                      'reason': 'provider_invalid_answer'}
    return None, {'status': 'complete', 'not_before': 0, 'reason': ''}
