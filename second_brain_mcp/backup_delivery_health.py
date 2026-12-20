"""Read local delivery evidence only: no SDK, credentials, network, or decryption."""
from datetime import datetime, timezone
import os
from pathlib import Path

from .backup_delivery_state import destination, read_delivery, timestamp
from .health_policy import backup_age_limit


def offhost_backup_health(environ=None, *, now=None):
    env = os.environ if environ is None else environ
    names = ('STATE_DIR', 'BUCKET', 'PREFIX')
    values = [env.get('SECOND_BRAIN_OFFHOST_BACKUP_' + name, '') for name in names]
    maximum, max_valid = backup_age_limit(env.get('SECOND_BRAIN_OFFHOST_BACKUP_MAX_AGE_SECONDS'))
    status = {'configured': any(values), 'ok': False, 'delivery_fresh': False,
              'recovery_verified': False, 'evidence_scope': 'local_receipt_of_remote_ciphertext_readback',
              'max_age_seconds': maximum, 'reasons': []}
    if not status['configured']:
        return status
    reasons = status['reasons']
    try:
        directory, bucket, prefix = values
        if not all(values) or not Path(directory).is_absolute() or not max_valid:
            raise ValueError('invalid configuration')
        expected = destination(bucket, prefix)
    except (TypeError, ValueError):
        reasons.append('offhost_backup_config_invalid')
        return status
    try:
        value = read_delivery(directory, expected)
        current = now or datetime.now(timezone.utc)
        attempt, success = value['last_attempt'], value['last_success']
        timestamps = [attempt['started_at']]
        if attempt['finished_at'] is not None:
            timestamps.append(attempt['finished_at'])
        if success is not None:
            timestamps.extend([success['backup_created_at'], success['verified_at']])
        if any((timestamp(stamp) - current).total_seconds() > 300 for stamp in timestamps):
            raise ValueError('future receipt')
    except FileNotFoundError:
        reasons.append('offhost_backup_receipt_missing')
        return status
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        reasons.append('offhost_backup_receipt_invalid')
        return status
    status.update({'last_attempt': attempt, 'last_success': success})
    if success is None:
        reasons.append('offhost_backup_never_verified')
    else:
        age = max(0, int((current - timestamp(success['verified_at'])).total_seconds()))
        backup_age = max(0, int((current - timestamp(success['backup_created_at'])).total_seconds()))
        status.update({'age_seconds': age, 'backup_age_seconds': backup_age,
                       'delivery_fresh': age <= maximum and backup_age <= maximum})
        if not status['delivery_fresh']:
            reasons.append('offhost_backup_stale')
        if not success['retention_cleanup_complete']:
            reasons.append('offhost_backup_cleanup_pending')
    if attempt['status'] == 'failed':
        reasons.append('offhost_backup_attempt_failed')
    if attempt['status'] == 'running':
        age = (current - timestamp(attempt['started_at'])).total_seconds()
        if age > 1800:
            reasons.append('offhost_backup_attempt_interrupted')
        status['attempt_in_progress'] = age <= 1800
    status['ok'] = not reasons
    return status
