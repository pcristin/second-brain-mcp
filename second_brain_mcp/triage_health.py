"""Read-only triage diagnostics, independent of a functioning ledger."""
from __future__ import annotations
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

HEARTBEAT_REL = '.second-brain-state/triage-worker-heartbeat.json'
MAX_HEARTBEAT_AGE = 600


def record_worker_heartbeat(root: Path, *, now: float | None = None) -> None:
    path = Path(root) / HEARTBEAT_REL
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError('unsafe_triage_heartbeat_path')
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, staging = tempfile.mkstemp(prefix='.heartbeat-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump({'updated_at': time.time() if now is None else now, 'pid': os.getpid()}, handle)
        os.replace(staging, path)
    finally:
        if os.path.exists(staging): os.unlink(staging)


def triage_health(root: Path, config) -> dict:
    result = {'enabled': config.enabled, 'ok': True, 'reasons': [], 'queue': {},
              'database': 'disabled', 'integrity': 'unchecked', 'worker_age_seconds': None}
    reasons = result['reasons']
    if config.error: reasons.append('triage_config_invalid')
    if not config.enabled:
        result['ok'] = not reasons
        return result
    path = Path(root) / '.second-brain-state/triage.sqlite3'
    if path.parent.is_symlink() or path.is_symlink():
        result['database'] = 'unsafe'; reasons.append('triage_database_unsafe')
    elif not path.is_file():
        result['database'] = 'missing'; reasons.append('triage_database_missing')
    else:
        db = None
        try:
            # No TriageStore constructor: health must never create or migrate state.
            db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.2)
            if db.execute('PRAGMA user_version').fetchone()[0] != 1:
                result['database'] = 'unsupported'; reasons.append('triage_schema_unsupported')
            else:
                result['queue'] = dict(db.execute('SELECT state,COUNT(*) FROM jobs GROUP BY state'))
                suspended = db.execute("SELECT value FROM state WHERE key='auth_suspended'").fetchone()
                if suspended and json.loads(suspended[0]) is not None:
                    reasons.append('triage_auth_suspended')
                result['database'] = 'ok'
                deadline = time.monotonic() + 1
                db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
                check = db.execute('PRAGMA quick_check(1)').fetchone()
                if check != ('ok',): raise sqlite3.DatabaseError('integrity')
                result['integrity'] = 'ok'
        except sqlite3.OperationalError as error:
            code = getattr(error, 'sqlite_errorcode', 0) & 0xff
            if code == sqlite3.SQLITE_INTERRUPT and result['database'] == 'ok':
                result['integrity'] = 'deferred'; reasons.append('triage_integrity_check_deferred')
            else:
                result['database'] = 'busy' if code in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED} else 'unavailable'
                reasons.append('triage_database_' + result['database'])
        except (sqlite3.DatabaseError, ValueError):
            result['database'] = 'corrupt'; reasons.append('triage_database_corrupt')
        finally:
            if db is not None: db.close()
    heartbeat = Path(root) / HEARTBEAT_REL
    try:
        if heartbeat.parent.is_symlink() or heartbeat.is_symlink(): raise ValueError('unsafe')
        value = json.loads(heartbeat.read_text())
        age = time.time() - float(value['updated_at'])
        if not -5 <= age <= MAX_HEARTBEAT_AGE:
            reasons.append('triage_worker_stale')
        result['worker_age_seconds'] = max(0, int(age))
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        reasons.append('triage_worker_missing')
    result['ok'] = not reasons
    return result
