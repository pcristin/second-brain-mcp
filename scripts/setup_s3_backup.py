#!/usr/bin/env python3
"""Enter S3-compatible credentials privately and check an independently saved recovery key."""
import argparse
import getpass
import hmac
import json
import os
from pathlib import Path
import stat
import sys
import uuid
import warnings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.backup_export import _directory


def _private(info, directory=False):
    correct_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not correct_type or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('Expected an owner-only directory or regular file')


def save_credentials(path, access_key, secret_key):
    for value in (access_key, secret_key):
        if not value or len(value) > 512 or any(not 33 <= ord(c) <= 126 for c in value):
            raise ValueError('Credentials must be nonempty printable ASCII without whitespace')
    path = Path(path)
    payload = json.dumps({'access_key_id': access_key, 'secret_access_key': secret_key}) + '\n'
    with _directory(path.parent) as directory:
        _private(os.fstat(directory), directory=True)
        temporary = '.credentials-' + uuid.uuid4().hex
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, 'w') as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            # Publish without replacing any existing file, even a symlink.
            os.link(temporary, path.name, src_dir_fd=directory,
                    dst_dir_fd=directory, follow_symlinks=False)
            os.fsync(directory)
        finally:
            os.unlink(temporary, dir_fd=directory)


def verify_recovery_key(path, supplied):
    path = Path(path)
    with _directory(path.parent) as directory:
        _private(os.fstat(directory), directory=True)
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, 'rb') as handle:
            _private(os.fstat(handle.fileno()))
            key = handle.read(4097).strip()
    if not 32 <= len(key) <= 4096:
        raise ValueError('Existing backup key has an invalid size')
    return hmac.compare_digest(key, supplied.strip().encode('utf-8'))


def _hidden_input(prompt):
    # getpass otherwise falls back to echoed input when terminal control fails.
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        return getpass.getpass(prompt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['credentials', 'verify-key'])
    parser.add_argument('--directory', type=Path, default=Path.home() / '.config/second-brain')
    args = parser.parse_args()
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.exit(1, 'Run this in your own interactive terminal; secrets are never accepted in arguments or pipes.\n')
    try:
        if args.action == 'credentials':
            args.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            access = _hidden_input('S3-compatible storage Access Key (hidden): ')
            secret = _hidden_input('S3-compatible storage Secret Key (hidden): ')
            save_credentials(args.directory / 's3-credentials.json', access, secret)
            print('Credentials saved privately. No backup has been uploaded or scheduled.')
        else:
            supplied = _hidden_input('Paste the existing recovery key from the external key store (hidden): ')
            if not verify_recovery_key(args.directory / 'backup.key', supplied):
                parser.exit(1, 'The saved copy does not match the existing backup key. Nothing was changed.\n')
            print('Saved copy matches the existing backup key. This does not replace an independent restore test.')
    except (ValueError, OSError, getpass.GetPassWarning):
        parser.exit(1, 'Setup failed. Check owner-only permissions, key format, and whether credentials already exist. No existing file was overwritten.\n')


if __name__ == '__main__':
    main()
