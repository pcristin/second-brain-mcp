"""Export a verified ciphertext bundle locally; this does not establish recovery."""
from contextlib import contextmanager
import ctypes
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import uuid


RECEIPT = 'latest-verified.json'
ARCHIVE_PATTERN = r'second-brain-private-\d{8}T\d{6}Z-[0-9a-f]{8}\.tar\.gz\.gpg'
RECEIPT_FIELDS = {'archive', 'sha256', 'files', 'created_at', 'verified',
                  'raw_files', 'triage_state', 'encrypted'}
BLOCK_SIZE = 1024 * 1024


@contextmanager
def _directory(path, *, search_only=False):
    """Open each path component without following any symlinks."""
    path = Path(path).absolute()
    if '..' in path.parts:
        raise ValueError('directory paths must not contain parent traversal')
    access = getattr(os, 'O_PATH', getattr(os, 'O_SEARCH', os.O_RDONLY)) if search_only else os.O_RDONLY
    flags = access | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open('/', flags)
    try:
        for part in path.parts[1:]:
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        yield fd
    finally:
        os.close(fd)


def checked_local_path(path):
    """Normalize parent components only after checking the path they cancel."""
    path = Path(path).absolute()
    result = Path(path.anchor)
    for part in path.parts[1:]:
        if part == "..":
            # Lexically removing link/.. can silently redirect a local command.
            with _directory(result, search_only=True):
                result = result.parent
        else:
            result /= part
    return result


@contextmanager
def _regular_file(directory_fd, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    with os.fdopen(fd, 'rb') as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError('backup inputs must be regular files')
        yield handle


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate receipt field')
        result[key] = value
    return result


def _receipt(handle):
    raw = handle.read(65537)
    if len(raw) > 65536:
        raise ValueError('backup receipt is too large')
    try:
        receipt = json.loads(raw, object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('invalid backup receipt') from exc
    if not isinstance(receipt, dict) or set(receipt) != RECEIPT_FIELDS:
        raise ValueError('invalid backup receipt fields')
    if receipt['verified'] is not True or receipt['encrypted'] is not True:
        raise ValueError('receipt must confirm verified encrypted backup')
    if not isinstance(receipt['archive'], str) or not re.fullmatch(ARCHIVE_PATTERN, receipt['archive']):
        raise ValueError('unsafe archive filename')
    if not isinstance(receipt['sha256'], str) or not re.fullmatch('[0-9a-f]{64}', receipt['sha256']):
        raise ValueError('invalid ciphertext digest')
    if any(type(receipt[field]) is not int or receipt[field] < 0 for field in ('files', 'raw_files')):
        raise ValueError('invalid receipt file counts')
    if receipt['raw_files'] > receipt['files'] or type(receipt['triage_state']) is not bool:
        raise ValueError('invalid receipt metadata')
    try:
        timestamp = datetime.fromisoformat(receipt['created_at'])
        if timestamp.tzinfo is None:
            raise ValueError('receipt timestamp must include timezone')
    except (TypeError, ValueError) as exc:
        raise ValueError('invalid receipt timestamp') from exc
    return receipt, raw


def _copy_ciphertext(source, destination):
    digest = hashlib.sha256()
    for block in iter(lambda: source.read(BLOCK_SIZE), b''):
        digest.update(block)
        destination.write(block)
    destination.flush()
    os.fsync(destination.fileno())
    return digest.hexdigest()


def _digest(handle):
    handle.seek(0)
    digest = hashlib.sha256()
    for block in iter(lambda: handle.read(BLOCK_SIZE), b''):
        digest.update(block)
    return digest.hexdigest()


def _fingerprint(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _unchanged(handle, directory_fd, name, before):
    entry = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    if (_fingerprint(os.fstat(handle.fileno())) != before or _fingerprint(entry) != before):
        raise ValueError('backup input changed during export')


def _publish(directory_fd, staging, destination, *, source_fd=None):
    """Publish a directory without replacing even a concurrently created empty dir."""
    if sys.platform == 'darwin':
        operation, flags = 'renameatx_np', 4  # RENAME_EXCL
    else:
        operation, flags = 'renameat2', 1  # RENAME_NOREPLACE
    rename = getattr(ctypes.CDLL(None, use_errno=True), operation, None)
    if rename is None:
        raise OSError(f'Atomic directory creation requires {operation} on this system.')
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if source_fd is None:
        source_fd = directory_fd
    if rename(source_fd, os.fsencode(staging), directory_fd, os.fsencode(destination), flags):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def export_private_backup(source_dir, destination):
    """Copy only the current ciphertext and strict receipt into a NEW directory.

    Receipt assertions are trusted local metadata, not cryptographic signatures.
    No key is read, no decryption or network transfer is performed, and no backup
    is pruned. The destination parent must already exist on a POSIX filesystem
    supporting exclusive directory rename (Linux renameat2 or macOS renameatx_np).
    """
    destination = Path(destination).absolute()
    if destination.name in ('', '.', '..'):
        raise ValueError('destination must be a new named directory')
    with _directory(source_dir) as source_fd, _directory(destination.parent) as parent_fd:
        try:
            os.stat(destination.name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise ValueError('export destination must not exist')
        with _regular_file(source_fd, RECEIPT) as receipt_file:
            receipt_before = _fingerprint(os.fstat(receipt_file.fileno()))
            receipt, raw_receipt = _receipt(receipt_file)
            with _regular_file(source_fd, receipt['archive']) as source:
                archive_before = _fingerprint(os.fstat(source.fileno()))
                if archive_before[2] == 0:
                    raise ValueError('ciphertext must not be empty')
                staging = '.backup-export-' + uuid.uuid4().hex
                os.mkdir(staging, mode=0o700, dir_fd=parent_fd)
                try:
                    stage_fd = os.open(staging, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
                    try:
                        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                        fd = os.open(receipt['archive'], flags, 0o600, dir_fd=stage_fd)
                        with os.fdopen(fd, 'w+b') as copied:
                            if _copy_ciphertext(source, copied) != receipt['sha256']:
                                raise ValueError('source ciphertext digest mismatch')
                            if _digest(copied) != receipt['sha256']:
                                raise ValueError('exported ciphertext digest mismatch')
                        fd = os.open(RECEIPT, flags, 0o600, dir_fd=stage_fd)
                        with os.fdopen(fd, 'wb') as copied_receipt:
                            copied_receipt.write(raw_receipt)
                            copied_receipt.flush()
                            os.fsync(copied_receipt.fileno())
                        _unchanged(source, source_fd, receipt['archive'], archive_before)
                        _unchanged(receipt_file, source_fd, RECEIPT, receipt_before)
                        os.fsync(stage_fd)
                    finally:
                        os.close(stage_fd)
                    _publish(parent_fd, staging, destination.name)
                    os.fsync(parent_fd)
                finally:
                    try:
                        shutil.rmtree(staging, dir_fd=parent_fd)
                    except FileNotFoundError:
                        pass
    return {'status': 'exported_verified_ciphertext', 'destination': str(destination),
            'archive': receipt['archive'], 'sha256': receipt['sha256']}
