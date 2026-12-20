#!/usr/bin/env python3
"""Read-only S3 recovery drill. Secrets stay in memory and GPG's stdin pipe."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import getpass
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import sys
import warnings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.backup_export import _receipt
from second_brain_mcp.backup_s3 import _keys, _pointer, _small_object
from second_brain_mcp.private_backup import restore_private_backup
from second_brain_mcp.repository_backup import _git
from second_brain_mcp.backup_s3_client import ENDPOINT, REGION, check_storage_settings
from second_brain_mcp.backup_delivery_state import validate_destination


def client_from_secrets(access_key, secret_key):
    check_storage_settings(ENDPOINT, REGION)
    import boto3
    from botocore.config import Config
    session = boto3.session.Session(aws_access_key_id=access_key,
        aws_secret_access_key=secret_key, region_name=REGION)
    return session.client('s3', endpoint_url=ENDPOINT, verify=True,
        config=Config(signature_version='s3v4', connect_timeout=10, read_timeout=60,
                      retries={'mode': 'standard', 'max_attempts': 3},
                      s3={'addressing_style': 'path'}))


def hidden(prompt):
    # getpass normally falls back to echoed stdin; forbid that fallback.
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        value = getpass.getpass(prompt)
    if not value or any(c in value for c in '\r\n\0'):
        raise ValueError('invalid hidden input')
    return value


class CleanupIncomplete(RuntimeError):
    """A private destination moved or could not be safely removed."""


def _identity(info):
    return info.st_dev, info.st_ino


def _trusted_parent(destination):
    """Walk without following links; pin the parent before creating any files."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open('/', flags)
    chain = []
    try:
        current = Path('/')
        for part in ('', *destination.parent.parts[1:]):
            if part:
                next_fd = os.open(part, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = next_fd
                current = current / part
            info = os.fstat(descriptor)
            trusted_sticky = (current in {Path('/tmp'), Path('/private/tmp')}
                              and info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX))
            if (info.st_uid not in {0, os.geteuid()}
                    or (info.st_mode & 0o022 and not trusted_sticky)):
                raise ValueError('destination has an untrusted mutable ancestor')
            chain.append((current, _identity(info)))
        info = os.fstat(descriptor)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError('destination parent must be owner-only (chmod 700)')
        return descriptor, chain
    except BaseException:
        os.close(descriptor)
        raise


class PinnedDestination:
    def __init__(self, path, parent_fd, descriptor, chain):
        self.path, self.parent_fd, self.descriptor = path, parent_fd, descriptor
        self.identity = _identity(os.fstat(descriptor))
        self.chain = [*chain, (path, self.identity)]

    def check(self):
        for path, identity in self.chain:
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode) or _identity(info) != identity:
                raise ValueError('recovery destination path changed')

    def cleanup(self):
        # The parent FD still refers to the original directory after a rename.
        # Never traverse the possibly replaced absolute destination path.
        info = os.stat(self.path.name, dir_fd=self.parent_fd, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode) or _identity(info) != self.identity:
            raise CleanupIncomplete('recovery destination changed; cleanup not verified')
        shutil.rmtree(self.path.name, dir_fd=self.parent_fd)


@contextmanager
def private_destination(destination):
    """Reserve and pin a new private directory beneath trusted ancestors."""
    destination = Path(destination).absolute()
    if '..' in destination.parts or destination.is_symlink():
        raise ValueError('destination must be a new direct child of a private directory')
    if not shutil.rmtree.avoids_symlink_attacks:
        raise ValueError('platform lacks descriptor-safe directory cleanup')
    try:
        parent_fd, chain = _trusted_parent(destination)
    except OSError as exc:
        raise ValueError('destination parents must be directories, not symlinks') from exc
    descriptor = None
    try:
        os.mkdir(destination.name, mode=0o700, dir_fd=parent_fd)
        descriptor = os.open(destination.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                             dir_fd=parent_fd)
        pinned = PinnedDestination(destination, parent_fd, descriptor, chain)
        try:
            pinned.check()
            yield pinned
            pinned.check()
        except BaseException:
            try:
                pinned.cleanup()
            except (OSError, CleanupIncomplete) as exc:
                raise CleanupIncomplete('private recovery files may remain; inspect the original directory') from exc
            raise
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent_fd)


def download_generation(client, directory, *, bucket, prefix='second-brain'):
    raw, _ = _small_object(client, bucket, prefix + '/latest.json')
    if raw is None:
        raise ValueError('latest pointer missing')
    pointer = _pointer(raw)
    archive_key, receipt_key = _keys(prefix, pointer['archive'])
    raw_receipt, _ = _small_object(client, bucket, receipt_key)
    if raw_receipt is None:
        raise ValueError('backup receipt missing')
    receipt, _ = _receipt(io.BytesIO(raw_receipt))
    if any(receipt[k] != pointer[k] for k in ('archive', 'sha256', 'created_at')):
        raise ValueError('backup receipt does not match pointer')
    archive = directory / pointer['archive']
    response = client.get_object(Bucket=bucket, Key=archive_key)
    digest, size = hashlib.sha256(), 0
    with response['Body'] as stream, archive.open('xb') as output:
        if response.get('ContentLength') != pointer['bytes']:
            raise ValueError('ciphertext length mismatch')
        while block := stream.read(min(1024 * 1024, pointer['bytes'] - size + 1)):
            size += len(block)
            if size > pointer['bytes']:
                raise ValueError('ciphertext exceeds expected length')
            digest.update(block)
            output.write(block)
    if size != pointer['bytes'] or digest.hexdigest() != pointer['sha256']:
        raise ValueError('ciphertext integrity mismatch')
    archive.chmod(0o600)
    return archive, receipt


def verify_histories(snapshot, destination):
    metadata = json.loads((snapshot / 'recovery/repositories.json').read_text())
    if metadata.get('version') != 1:
        raise ValueError('unsupported repository recovery metadata')
    result = {}
    for kind in ('application', 'memories'):
        item = metadata[kind]
        # Fixed paths prevent recovery metadata from selecting arbitrary inputs.
        if item['bundle'] != f'recovery/{kind}.bundle':
            raise ValueError('invalid repository bundle path')
        bundle = snapshot / item['bundle']
        clone = destination / kind
        # No checkout: never execute filters or materialize code from the backup.
        _git(destination, 'clone', '--bare', str(bundle), str(clone))
        _git(clone, 'bundle', 'verify', str(bundle))
        _git(clone, 'fsck', '--full', '--strict')
        commit = _git(clone, 'rev-parse', '--verify', 'HEAD^{commit}')
        if commit != item['commit']:
            raise ValueError('recovered repository commit mismatch')
        result[kind] = {'commit': commit, 'fsck': 'passed', 'bare_clone': True}
    return result


def run_drill(client, destination, passphrase, *, bucket=None, prefix=None):
    bucket = bucket or os.environ.get("SECOND_BRAIN_OFFHOST_BACKUP_BUCKET", "")
    prefix = prefix or os.environ.get("SECOND_BRAIN_OFFHOST_BACKUP_PREFIX", "second-brain")
    validate_destination(bucket, prefix)
    old_umask = os.umask(0o077)
    try:
        with private_destination(destination) as pinned:
            target = pinned.path
            # The outer pinned guard owns cleanup; no cleanup through an absolute
            # TemporaryDirectory path that could have been replaced meanwhile.
            download = target / '.download'
            download.mkdir(mode=0o700)
            archive, remote = download_generation(client, download, bucket=bucket, prefix=prefix)
            pinned.check()
            restored = restore_private_backup(archive, target / 'snapshot', passphrase=passphrase)
            pinned.check()
            if restored['files'] != remote['files'] or restored['created_at'] != remote['created_at']:
                raise ValueError('restored manifest does not match remote receipt')
            histories = verify_histories(target / 'snapshot', target)
            pinned.check()
            shutil.rmtree('.download', dir_fd=pinned.descriptor)
            report = {'status': 'isolated_restore_verified', 'verified_at': datetime.now(timezone.utc).isoformat(),
                'platform': platform.system(), 'archive': remote['archive'], 'sha256': remote['sha256'],
                'files': restored['files'], 'histories': histories,
                'independent_machine_verified': False, 'key_retrieval_verified': False,
                'owner_attestation_required': 'Record independent machine and the external key store retrieval separately.'}
            (target / 'recovery-report.json').write_text(json.dumps(report, indent=2) + '\n')
            return report
    finally:
        os.umask(old_umask)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination', type=Path, required=True,
                        help='new directory under an existing mode-0700 parent; plaintext retained on success')
    args = parser.parse_args()
    try:
        if not sys.stdin.isatty():
            raise ValueError('run interactively in a private terminal')
        for program in ('git', 'gpg'):
            if not shutil.which(program):
                raise ValueError('install Git and GnuPG before running')
        client = client_from_secrets(hidden('S3-compatible access key ID: '), hidden('S3-compatible secret access key: '))
        report = run_drill(client, args.destination, hidden('Existing decryption key from the external key store: '))
        print(json.dumps(report, indent=2))
        return 0
    except CleanupIncomplete:
        print('Recovery drill failed and cleanup could not be verified. Private recovery files may remain; '
              'inspect the original destination before retrying.', file=sys.stderr)
        return 1
    except (Exception, KeyboardInterrupt):
        # SDK/subprocess exceptions can contain URLs or credentials; never print them.
        print('Recovery drill failed. Check private destination, tools, credentials and backup integrity. '
              'No successful recovery was recorded.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
