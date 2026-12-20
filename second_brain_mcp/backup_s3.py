"""Deliver verified ciphertext, with a bounded managed-generation retention policy."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from .backup_export import (ARCHIVE_PATTERN, BLOCK_SIZE, RECEIPT, _directory,
                            _receipt, _unique_object, export_private_backup)

from .backup_s3_journal import PendingJournal
from .backup_delivery_state import DeliveryState, validate_destination

POINTER_FIELDS = {'version', 'archive', 'sha256', 'bytes', 'created_at', 'previous_archive'}
MAX_ARCHIVE_BYTES = 5 * 1024 ** 3
MAX_JSON_BYTES = 65536


def _archive(value):
    return isinstance(value, str) and re.fullmatch(ARCHIVE_PATTERN, value)


def _keys(prefix, archive):
    if not _archive(archive):
        raise ValueError('invalid managed archive')
    base = prefix + '/' + archive.removesuffix('.tar.gz.gpg')
    return base + '/archive.gpg', base + '/receipt.json'


def _timestamp(value):
    if not isinstance(value, str):
        raise ValueError('invalid timestamp')
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        raise ValueError('timestamp requires timezone')
    return timestamp


def _pointer(raw):
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError('pointer exceeds size limit')
    value = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(value, dict) or set(value) != POINTER_FIELDS:
        raise ValueError('invalid pointer fields')
    if type(value['version']) is not int or value['version'] != 1 or not _archive(value['archive']):
        raise ValueError('invalid pointer version or archive')
    if (not isinstance(value['sha256'], str) or not re.fullmatch('[0-9a-f]{64}', value['sha256'])
            or type(value['bytes']) is not int or not 0 < value['bytes'] <= MAX_ARCHIVE_BYTES):
        raise ValueError('invalid pointer digest or size')
    previous = value['previous_archive']
    if previous is not None and (not _archive(previous) or previous == value['archive']):
        raise ValueError('invalid previous generation')
    _timestamp(value['created_at'])
    return value


def _storage_if_match(etag):
    # Some S3-compatible servers require a bare ETag for conditional PUT.
    # latest.json is always a single-part object; reject wildcard/list/weak tags.
    if not isinstance(etag, str):
        raise ValueError('invalid S3-compatible conditional-write ETag')
    if etag.startswith('"') and etag.endswith('"'):
        etag = etag[1:-1]
    if not re.fullmatch(r'[0-9a-fA-F]{32}', etag):
        raise ValueError('invalid S3-compatible conditional-write ETag')
    return etag


def _get(client, bucket, key):
    try:
        return client.get_object(Bucket=bucket, Key=key)
    except Exception as exc:
        code = getattr(exc, 'response', {}).get('Error', {}).get('Code')
        if code in ('NoSuchKey', '404'):
            return None
        raise


def _small_object(client, bucket, key):
    response = _get(client, bucket, key)
    if response is None:
        return None, None
    with response['Body'] as body:
        raw = body.read(MAX_JSON_BYTES + 1)
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError('remote metadata exceeds size limit')
    return raw, response.get('ETag')


def _verify_archive(client, bucket, key, pointer):
    response = _get(client, bucket, key)
    if response is None:
        raise ValueError('remote archive is missing')
    digest, size = hashlib.sha256(), 0
    with response['Body'] as body:
        if response.get('ContentLength') != pointer['bytes']:
            raise ValueError('remote ciphertext size mismatch')
        while True:
            block = body.read(min(BLOCK_SIZE, pointer['bytes'] - size + 1))
            if not block:
                break
            size += len(block)
            if size > pointer['bytes']:
                raise ValueError('remote ciphertext exceeds expected size')
            digest.update(block)
    if size != pointer['bytes'] or digest.hexdigest() != pointer['sha256']:
        raise ValueError('remote ciphertext digest mismatch')


def _verify_generation(client, bucket, prefix, pointer, expected_receipt=None):
    archive_key, receipt_key = _keys(prefix, pointer['archive'])
    _verify_archive(client, bucket, archive_key, pointer)
    raw, _ = _small_object(client, bucket, receipt_key)
    if raw is None or (expected_receipt is not None and raw != expected_receipt):
        raise ValueError('remote receipt mismatch')
    receipt, _ = _receipt(io.BytesIO(raw))
    if any(receipt[field] != pointer[field] for field in ('archive', 'sha256', 'created_at')):
        raise ValueError('remote receipt does not match pointer')


def _cleanup_archive(client, bucket, prefix, previous):
    try:
        for key in _keys(prefix, previous):
            client.delete_object(Bucket=bucket, Key=key)
            response = _get(client, bucket, key)
            if response is not None:
                response['Body'].close()
                return False
        return True
    except Exception:
        return False


@contextmanager
def _locked_state(state_dir):
    with _directory(state_dir) as directory:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError('state directory must be owned by this user with mode 0700')
        fd = os.open('upload.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                     0o600, dir_fd=directory)
        with os.fdopen(fd, 'rb') as lock:
            info = os.fstat(lock.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                raise ValueError('invalid upload lock file')
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError('another backup upload is running') from exc
            yield


def _put_generation(client, bucket, prefix, bundle, pointer, raw_receipt):
    archive_key, receipt_key = _keys(prefix, pointer['archive'])
    existing = _get(client, bucket, archive_key)
    if existing is None:
        with (bundle / pointer['archive']).open('rb') as archive:
            client.put_object(Bucket=bucket, Key=archive_key, Body=archive,
                              ContentLength=pointer['bytes'], ContentType='application/octet-stream',
                              ACL='private', IfNoneMatch='*')
    else:
        existing['Body'].close()
        _verify_archive(client, bucket, archive_key, pointer)
    existing_receipt, _ = _small_object(client, bucket, receipt_key)
    if existing_receipt is None:
        client.put_object(Bucket=bucket, Key=receipt_key, Body=raw_receipt,
                          ContentType='application/json', ACL='private', IfNoneMatch='*')
    elif existing_receipt != raw_receipt:
        raise ValueError('immutable receipt already exists with different content')
    _verify_generation(client, bucket, prefix, pointer, raw_receipt)


def _report(pointer, cleaned):
    return {'status': 'remote_verified' if cleaned else 'remote_verified_cleanup_pending',
            'bytes': pointer['bytes'], 'sha256': pointer['sha256'],
            'archive': pointer['archive'], 'backup_created_at': pointer['created_at'],
            'verified_at': datetime.now(timezone.utc).isoformat(),
            'recovery_verified': False, 'retention_cleanup_complete': cleaned}


def _finish(client, bucket, prefix, pointer, journal):
    # Called only after the current remote generation and publication are verified.
    journal.record(pointer['previous_archive'])
    candidates = [name for name in journal.archives if name != pointer['archive']]
    failed = [name for name in candidates if not _cleanup_archive(client, bucket, prefix, name)]
    journal.save(failed)
    return _report(pointer, not failed)


def upload_private_backup(source_dir, state_dir, client=None, *, bucket, prefix='second-brain', client_factory=None):
    """Upload only strict exported ciphertext; never certify key custody or restore.

    One writer must own this prefix. The local lock serializes this host, while
    conditional writes reject conflicting remote publication. Incomplete uploads
    are retained for retry; unrelated keys are never listed or deleted.
    """
    validate_destination(bucket, prefix)
    with _locked_state(state_dir):
        delivery = DeliveryState(state_dir, bucket, prefix)
        delivery.begin()
        try:
            if client_factory is not None:
                client = client_factory()
            report = _upload_locked(source_dir, state_dir, client, bucket, prefix)
        except Exception:
            delivery.finish()
            raise
        delivery.finish(report)
        return report


def _upload_locked(source_dir, state_dir, client, bucket, prefix):
    versioning = client.get_bucket_versioning(Bucket=bucket)
    if versioning.get('Status') is not None:
        raise ValueError('bucket versioning requires a separately approved retention policy')
    journal = PendingJournal(state_dir, bucket, prefix)
    with tempfile.TemporaryDirectory(prefix='ciphertext-', dir=state_dir) as temporary:
        bundle = Path(temporary) / 'bundle'
        export_private_backup(source_dir, bundle)
        with (bundle / RECEIPT).open('rb') as handle:
            receipt, raw_receipt = _receipt(handle)
        age = (datetime.now(timezone.utc) - _timestamp(receipt['created_at'])).total_seconds()
        if not -300 <= age <= 36 * 3600:
            raise ValueError('backup receipt is stale or in the future')
        size = (bundle / receipt['archive']).stat().st_size
        if not 0 < size <= MAX_ARCHIVE_BYTES:
            raise ValueError('archive exceeds single-object upload limit')
        key = prefix + '/latest.json'
        old_raw, old_etag = _small_object(client, bucket, key)
        old = _pointer(old_raw) if old_raw is not None else None
        if old and _timestamp(old['created_at']) > _timestamp(receipt['created_at']):
            raise ValueError('refusing to replace a newer remote backup')
        pointer = dict(version=1, archive=receipt['archive'], sha256=receipt['sha256'],
                       bytes=size, created_at=receipt['created_at'],
                       previous_archive=old['archive'] if old else None)
        if old and old['archive'] == pointer['archive']:
            if any(old[field] != pointer[field] for field in ('sha256', 'bytes', 'created_at')):
                raise ValueError('immutable generation metadata mismatch')
            _verify_generation(client, bucket, prefix, old, raw_receipt)
            return _finish(client, bucket, prefix, old, journal)
        condition = {'IfNoneMatch': '*'} if old is None else {'IfMatch': _storage_if_match(old_etag)}
        journal.record(pointer['archive'], old['previous_archive'] if old else None)
        _put_generation(client, bucket, prefix, bundle, pointer, raw_receipt)
        raw = json.dumps(pointer, sort_keys=True).encode()
        client.put_object(Bucket=bucket, Key=key, Body=raw,
                          ContentType='application/json', ACL='private', **condition)
        readback, _ = _small_object(client, bucket, key)
        if readback != raw:
            raise ValueError('remote pointer readback mismatch; cleanup withheld')
        return _finish(client, bucket, prefix, pointer, journal)
