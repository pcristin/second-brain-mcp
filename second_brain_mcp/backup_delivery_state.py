"""Bounded local evidence of delivery; never contains credentials or restore claims."""
from datetime import datetime, timezone
import json
import os
import re
import stat
import uuid

from .backup_s3_client import ENDPOINT, REGION
from .backup_export import ARCHIVE_PATTERN, _directory, _regular_file, _unique_object

FILENAME = 'delivery-status.json'
MAX_BYTES = 16384
DESTINATION = {"endpoint": ENDPOINT, "region": REGION}


def validate_destination(bucket, prefix):
    if (not isinstance(bucket, str) or not re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]', bucket)
            or '..' in bucket or re.fullmatch(r'\d+\.\d+\.\d+\.\d+', bucket)):
        raise ValueError('invalid bucket name')
    if (not isinstance(prefix, str) or len(prefix) > 200
            or not re.fullmatch(r'[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*', prefix)):
        raise ValueError('invalid managed prefix')


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError('invalid delivery timestamp')
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError('delivery timestamp requires timezone')
    return parsed


def destination(bucket, prefix):
    validate_destination(bucket, prefix)
    return {**DESTINATION, 'bucket': bucket, 'prefix': prefix}


def validate(value, expected):
    if (not isinstance(value, dict) or set(value) != {'version', 'destination', 'last_attempt', 'last_success'}
            or type(value['version']) is not int or value['version'] != 1
            or value['destination'] != expected):
        raise ValueError('invalid delivery schema or destination')
    attempt = value['last_attempt']
    if (not isinstance(attempt, dict) or set(attempt) != {'started_at', 'finished_at', 'status'}
            or attempt['status'] not in {'running', 'failed', 'succeeded', 'cleanup_pending'}):
        raise ValueError('invalid delivery attempt')
    started = timestamp(attempt['started_at'])
    if attempt['status'] == 'running':
        if attempt['finished_at'] is not None:
            raise ValueError('running delivery has finish time')
    elif timestamp(attempt['finished_at']) < started:
        raise ValueError('invalid delivery attempt chronology')
    success = value['last_success']
    if success is not None:
        if (not isinstance(success, dict) or set(success) !=
                {'archive', 'sha256', 'bytes', 'backup_created_at', 'verified_at', 'retention_cleanup_complete'}
                or not isinstance(success['archive'], str)
                or not re.fullmatch(ARCHIVE_PATTERN, success['archive'])
                or not isinstance(success['sha256'], str)
                or not re.fullmatch('[0-9a-f]{64}', success['sha256'])
                or type(success['bytes']) is not int or not 0 < success['bytes'] <= 5 * 1024**3
                or type(success['retention_cleanup_complete']) is not bool):
            raise ValueError('invalid delivery success')
        created, verified = timestamp(success['backup_created_at']), timestamp(success['verified_at'])
        if (created - verified).total_seconds() > 300:
            raise ValueError('invalid delivery chronology')
    if attempt['status'] in {'succeeded', 'cleanup_pending'}:
        if success is None:
            raise ValueError('delivery success missing')
        if (success['retention_cleanup_complete'] != (attempt['status'] == 'succeeded')
                or not started <= timestamp(success['verified_at']) <= timestamp(attempt['finished_at'])):
            raise ValueError('inconsistent delivery success')
    return value


def read_delivery(state_dir, expected):
    with _directory(state_dir) as directory:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError('invalid delivery directory permissions')
        with _regular_file(directory, FILENAME) as handle:
            info = os.fstat(handle.fileno())
            if (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                raise ValueError('invalid delivery file permissions')
            raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError('delivery receipt too large')
    return validate(json.loads(raw, object_pairs_hook=_unique_object), expected)


class DeliveryState:
    """Caller holds upload.lock across begin, network operation, and finish."""
    def __init__(self, state_dir, bucket, prefix):
        self.state_dir = state_dir
        expected = destination(bucket, prefix)
        try:
            self.value = read_delivery(state_dir, expected)
        except FileNotFoundError:
            self.value = {'version': 1, 'destination': expected, 'last_attempt': None, 'last_success': None}

    def save(self):
        validate(self.value, self.value['destination'])
        raw = json.dumps(self.value, sort_keys=True).encode()
        temporary = '.delivery-' + uuid.uuid4().hex
        with _directory(self.state_dir) as directory:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, 'wb') as handle:
                    handle.write(raw)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, FILENAME, src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
            finally:
                try:
                    os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass

    def begin(self):
        self.value['last_attempt'] = {'started_at': datetime.now(timezone.utc).isoformat(),
                                      'finished_at': None, 'status': 'running'}
        self.save()

    def finish(self, report=None):
        attempt = self.value['last_attempt']
        attempt['finished_at'] = datetime.now(timezone.utc).isoformat()
        attempt['status'] = 'failed'
        if report is not None:
            self.value['last_success'] = {field: report[field] for field in
                ('archive', 'sha256', 'bytes', 'backup_created_at', 'verified_at', 'retention_cleanup_complete')}
            attempt['status'] = 'succeeded' if report['retention_cleanup_complete'] else 'cleanup_pending'
        self.save()
