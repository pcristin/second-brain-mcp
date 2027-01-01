"""Durable, leased derived project views; canonical memories are never mutated."""
import json
import math
import re
import time
import uuid
from .project_catalog import canonical_json
from .triage_store import TriageStore

PREFIX = 'project_state:'


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _strings(value):
    return isinstance(value, list) and all(isinstance(item, str) and item for item in value) and len(set(value)) == len(value)


def _score(value):
    return _number(value) and 0 <= value <= 1


def _result_valid(result, task, record):
    from .project_full_context import STRATEGY
    from .read_verification import (CONFIDENCE_FLOOR, PROBABILITY_FLOOR,
                                    SOURCE_CONFIDENCE_FLOOR, SOURCE_PROBABILITY_FLOOR, POLICY)
    if (not isinstance(result, dict) or result.get('status') not in {'verified', 'partial'}
            or result.get('model') != record['model'] or result.get('policy_version') != POLICY):
        return False
    coverage = result.get('coverage', {})
    if (not isinstance(coverage, dict) or coverage.get('complete') is not True
            or type(coverage.get('requested_sources')) is not int
            or type(coverage.get('examined_sources')) is not int
            or coverage.get('requested_sources') != len(task['paths'])
            or coverage.get('examined_sources') != len(task['paths'])):
        return False
    sources = result.get('sources')
    if not isinstance(sources, list) or len(sources) != len(task['paths']):
        return False
    by_path = {}
    full_context = record.get('strategy') == STRATEGY
    for source in sources:
        if not isinstance(source, dict) or not isinstance(source.get('path'), str):
            return False
        path = source['path']
        if full_context:
            if (set(source) != {'path','content_sha256','judgment','usable'}
                    or path not in task['paths'] or path in by_path
                    or source['content_sha256'] != record['hashes'].get(path)
                    or source['judgment'] != 'unchecked' or source['usable'] is not False):
                return False
            by_path[path] = source
            continue
        if (path not in task['paths'] or path in by_path
                or source.get('content_sha256') != record['hashes'].get(path)
                or source.get('judgment') not in {'relevant', 'historical', 'irrelevant', 'unclear'}
                or not isinstance(source.get('usable'), bool)
                or not _score(source.get('confidence')) or not _score(source.get('selected_probability'))):
            return False
        if source['usable'] and (source['judgment'] != 'relevant'
                or source['confidence'] < SOURCE_CONFIDENCE_FLOOR
                or source['selected_probability'] < SOURCE_PROBABILITY_FLOOR):
            return False
        by_path[path] = source
    decisions = result.get('claims')
    if not isinstance(decisions, list) or len(decisions) != 1 or not isinstance(decisions[0], dict):
        return False
    decision = decisions[0]
    claim = record['claims'][task['claim']]
    if (decision.get('text') != claim['text'] or decision.get('citation_paths') != claim['citation_paths']
            or decision.get('judgment') not in {'supported', 'contradicted', 'insufficient'}
            or not isinstance(decision.get('usable'), bool)
            or not _score(decision.get('confidence')) or not _score(decision.get('selected_probability'))):
        return False
    applicability = decision.get('citation_applicability')
    if (not isinstance(applicability, dict)
            or applicability.get('judgment') not in {'relevant', 'historical', 'irrelevant', 'unclear'}
            or not isinstance(applicability.get('usable'), bool)
            or not _score(applicability.get('confidence'))
            or not _score(applicability.get('selected_probability'))):
        return False
    if applicability['usable'] and (applicability['judgment'] != 'relevant'
            or applicability['confidence'] < SOURCE_CONFIDENCE_FLOOR
            or applicability['selected_probability'] < SOURCE_PROBABILITY_FLOOR):
        return False
    return not decision['usable'] or (
        decision['judgment'] == 'supported' and decision['confidence'] >= CONFIDENCE_FLOOR
        and decision['selected_probability'] >= PROBABILITY_FLOOR
        and applicability['usable'])


def _record_valid(record):
    from .read_verification import MAX_SOURCES
    from .project_full_context import MAX_DOCUMENTS, STRATEGY
    if not isinstance(record, dict):
        return False
    if any(not isinstance(record.get(name), str) for name in
           ('fingerprint', 'project', 'query', 'as_of', 'since', 'model', 'status', 'reason', 'lease')):
        return False
    if record['status'] not in {'pending', 'retry_wait', 'blocked', 'stale', 'complete'}:
        return False
    if record.get('strategy', 'batched') not in {'batched', STRATEGY}:
        return False
    full_context = record.get('strategy') == STRATEGY
    if full_context and record['model'] != 'jev-1.14.0':
        return False
    if not re.fullmatch('[0-9a-f]{64}', record['fingerprint']):
        return False
    for name in ('created', 'expires', 'lease_until', 'not_before'):
        if not _number(record.get(name)) or record[name] < 0:
            return False
    if 'updated' in record and not _number(record['updated']):
        return False
    if record.get('recheck_at') is not None and not _number(record['recheck_at']):
        return False
    if (type(record.get('attempts')) is not int or record['attempts'] < 0
            or type(record.get('limit')) is not int):
        return False
    from .temporal_selection import parse_temporal_timestamp
    try:
        if parse_temporal_timestamp(record['as_of'], field='as_of') is None:
            return False
    except (TypeError, ValueError):
        return False
    if 'reuse_identity' in record:
        if (not isinstance(record['reuse_identity'], str)
                or not re.fullmatch('[0-9a-f]{64}', record['reuse_identity'])
                or not isinstance(record.get('scope_as_of'), str)):
            return False
        try:
            if record['scope_as_of'] and parse_temporal_timestamp(record['scope_as_of'], field='as_of') != parse_temporal_timestamp(record['as_of'], field='as_of'):
                return False
        except (TypeError, ValueError):
            return False
    paths = record.get('paths')
    hashes = record.get('hashes')
    claims = record.get('claims')
    tasks = record.get('tasks')
    errors = record.get('claim_errors', {})
    if (not _strings(paths) or not isinstance(hashes, dict) or not isinstance(claims, list)
            or not isinstance(tasks, list) or not isinstance(errors, dict)):
        return False
    if any(path not in paths or not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest)
           for path, digest in hashes.items()):
        return False
    if any(not isinstance(key, str) or not key.isdecimal() or int(key) >= len(claims)
           or not isinstance(reason, str) for key, reason in errors.items()):
        return False
    for claim in claims:
        if (not isinstance(claim, dict) or not isinstance(claim.get('text'), str)
                or not claim['text'] or not _strings(claim.get('citation_paths'))
                or not claim['citation_paths'] or not set(claim['citation_paths']) <= set(paths)):
            return False
    covered = {index: set() for index in range(len(claims))}
    seen = set()
    for task in tasks:
        if (not isinstance(task, dict) or type(task.get('claim')) is not int
                or not 0 <= task['claim'] < len(claims) or not _strings(task.get('paths'))
                or not task['paths'] or len(task['paths']) > (MAX_DOCUMENTS if full_context else MAX_SOURCES) or 'result' not in task):
            return False
        index = task['claim']
        if full_context and (task['paths'] != paths or covered[index]):
            return False
        if (not set(task['paths']) <= set(hashes)
                or not set(claims[index]['citation_paths']) <= set(task['paths'])
                or str(index) in errors):
            return False
        identity = (index, tuple(task['paths']))
        if identity in seen:
            return False
        seen.add(identity)
        covered[index].update(task['paths'])
        if task['result'] is not None and not _result_valid(task['result'], task, record):
            return False
        from .project_state_failures import valid_failure
        if not valid_failure(task, record):
            return False
        if task['result'] is not None and 'reuse_identity' in record:
            if (not _number(task.get('result_expires')) or task['result_expires'] < record['expires']
                    or not isinstance(task.get('checked_as_of'), str)):
                return False
            try:
                if parse_temporal_timestamp(task['checked_as_of'], field='as_of') is None:
                    return False
            except (TypeError, ValueError):
                return False
    for index, coverage in covered.items():
        if coverage and coverage != set(paths):
            return False
        if not coverage and str(index) not in errors and not (record['status'] == 'blocked' and record['reason']):
            return False
    return True


def _decode_record(raw):
    try:
        value = json.loads(raw)
        return value if _record_valid(value) else None
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return None


def _valid_rows(db, now):
    """Only derived records are removed; one damaged row cannot block healthy work."""
    valid = []
    rows = db.execute('SELECT key,value FROM state WHERE key GLOB ?', (PREFIX+'*',)).fetchall()
    for row in rows:
        record = _decode_record(row['value'])
        if record is None or record['expires'] <= now:
            db.execute('DELETE FROM state WHERE key=?', (row['key'],))
        else:
            valid.append((row['key'], record))
    return valid


class ProjectStateStore:
    def __init__(self, root):
        self.store = TriageStore(root)

    def remember(self, key, record, *, documents=()):
        if not isinstance(key, str) or not key.startswith(PREFIX):
            raise ValueError('invalid_project_state_key')
        now = time.time()
        with self.store.transaction() as db:
            row = db.execute('SELECT value FROM state WHERE key=?', (key,)).fetchone()
            old = _decode_record(row[0]) if row else None
            same_plan = (old is not None and all(old.get(k) == record.get(k) for k in
                         ('claims', 'paths', 'hashes', 'model', 'project', 'query', 'claim_errors', 'reuse_identity')))
            if same_plan and old.get('fingerprint') == record['fingerprint'] and old.get('expires', 0) > now:
                return old
            valid = _valid_rows(db, now)
            if len(valid) >= 32 and key not in {item[0] for item in valid}:
                return {**record, 'status': 'blocked', 'reason': 'project_state_queue_full'}
            value = {**record, 'created': now, 'expires': min(now+86400, record.get('recheck_at') or now+86400), 'lease': '',
                     'lease_until': 0, 'not_before': 0, 'attempts': 0}
            if documents:
                from .project_state_reuse import reuse_progress
                value = reuse_progress(old, value, documents, now)
            if not _record_valid(value):
                raise ValueError('invalid_project_state_record')
            db.execute('INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                       (key, canonical_json(value)))
            return value

    def lease(self):
        now = time.time()
        with self.store.transaction() as db:
            choices = _valid_rows(db, now)
            for key, record in sorted(choices, key=lambda pair: pair[1].get('updated', pair[1]['created'])):
                if (record['status'] not in {'pending', 'retry_wait'} or record['expires'] <= now
                        or record.get('lease_until', 0) > now or record.get('not_before', 0) > now):
                    continue
                record.update(lease=uuid.uuid4().hex, lease_until=now+120)
                db.execute('UPDATE state SET value=? WHERE key=?', (canonical_json(record), key))
                return key, record
        return None

    def finish(self, key, record, changes):
        if not isinstance(key, str) or not key.startswith(PREFIX):
            raise ValueError('invalid_project_state_key')
        with self.store.transaction() as db:
            row = db.execute('SELECT value FROM state WHERE key=?', (key,)).fetchone()
            current = _decode_record(row[0]) if row else None
            if current is None:
                if row:
                    db.execute('DELETE FROM state WHERE key=?', (key,))
                return False
            if (current.get('fingerprint') != record['fingerprint']
                    or current.get('lease') != record.get('lease')):
                return False
            current.update(changes, lease='', lease_until=0, updated=time.time())
            if not _record_valid(current):
                return False
            db.execute('UPDATE state SET value=? WHERE key=?', (canonical_json(current), key))
            return True
