"""Bounded local ownership journal for incomplete ciphertext deliveries."""
import json
import os
import re
import stat
import uuid

from .backup_export import ARCHIVE_PATTERN, _directory, _regular_file, _unique_object

MAX_PENDING = 32


class PendingJournal:
    def __init__(self, state_dir, bucket, prefix):
        self.state_dir, self.bucket, self.prefix = state_dir, bucket, prefix
        self.archives = []
        with _directory(state_dir) as directory:
            try:
                with _regular_file(directory, 'pending.json') as handle:
                    info = os.fstat(handle.fileno())
                    if (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600
                            or info.st_nlink != 1):
                        raise ValueError('invalid pending journal permissions')
                    raw = handle.read(16385)
            except FileNotFoundError:
                return
        if len(raw) > 16384:
            raise ValueError('pending journal exceeds limit')
        value = json.loads(raw, object_pairs_hook=_unique_object)
        if (not isinstance(value, dict) or set(value) != {'version', 'bucket', 'prefix', 'archives'}
                or type(value['version']) is not int or value['version'] != 1
                or value['bucket'] != bucket or value['prefix'] != prefix):
            raise ValueError('invalid pending journal destination or schema')
        self._validate(value['archives'])
        self.archives = value['archives']

    @staticmethod
    def _validate(archives):
        if (not isinstance(archives, list) or len(archives) > MAX_PENDING
                or any(not isinstance(name, str) or not re.fullmatch(ARCHIVE_PATTERN, name)
                       for name in archives) or len(set(archives)) != len(archives)):
            raise ValueError('invalid or full pending generation journal')

    def save(self, archives):
        self._validate(archives)
        raw = json.dumps(dict(version=1, bucket=self.bucket, prefix=self.prefix,
                              archives=archives), sort_keys=True).encode()
        temporary = '.pending-' + uuid.uuid4().hex
        with _directory(self.state_dir) as directory:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, 'wb') as handle:
                    handle.write(raw)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, 'pending.json', src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
            finally:
                try:
                    os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass
        self.archives = archives

    def record(self, *archives):
        self.save(list(dict.fromkeys(self.archives + [name for name in archives if name])))
