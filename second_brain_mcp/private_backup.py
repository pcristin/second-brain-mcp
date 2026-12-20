"""Owner-encrypted, complete knowledge snapshots; credentials stay outside archives."""
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import uuid
from .vault_updates import canonical_transaction_lock
from . import task_store

DIRECTORIES = ('wiki','reviews','templates','raw','second_brain_mcp','scripts','deploy')
ROOT_FILES = ('AGENTS.md','README.md','purpose.md','schema.md','pyproject.toml','uv.lock','config/slo-policy-v1.json')
DATABASES = ('.second-brain-state/triage.sqlite3','.second-brain-cache/retrieval.sqlite3',
             '.second-brain-state/attributed-captures.sqlite3', task_store.DB_REL)


def create_key(path):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_NOFOLLOW',0),0o600)
    with os.fdopen(fd,'w') as handle:
        handle.write(secrets.token_hex(32)+'\n');handle.flush();os.fsync(handle.fileno())
    return path


def _check_key(path):
    path=Path(path)
    if path.is_symlink() or not path.is_file():raise ValueError('backup key must be a regular file')
    if path.stat().st_mode & 0o077:raise ValueError('backup key permissions must be owner-only')
    if len(path.read_bytes().strip())<32:raise ValueError('backup key is too short')
    return path.resolve()


def _digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def _gpg(source,destination,key,*,decrypt=False,home,passphrase=None):
    Path(home).mkdir(mode=0o700,exist_ok=True)
    command=['gpg','--no-options','--homedir',str(home),'--batch','--yes','--no-symkey-cache',
             '--pinentry-mode','loopback','--output',str(destination)]
    command += ['--passphrase-fd','0'] if passphrase is not None else ['--passphrase-file',str(key)]
    command+=['--decrypt',str(source)] if decrypt else ['--symmetric','--cipher-algo','AES256','--compress-algo','none',str(source)]
    result=subprocess.run(command,input=(passphrase+"\n").encode() if passphrase is not None else None,
                          stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    if result.returncode:raise ValueError('encrypted backup authentication or GnuPG operation failed')


def _safe_files(root):
    files=[]
    for name in ROOT_FILES:
        p=root/name
        if p.is_file() and not p.is_symlink():files.append(p)
    for directory in DIRECTORIES:
        base=root/directory
        if base.is_symlink():raise ValueError('backup source directory is a symlink')
        if not base.exists():continue
        for p in sorted(base.rglob('*')):
            if p.is_symlink():raise ValueError('backup source contains a symlink')
            if p.is_file() and '__pycache__' not in p.parts and p.suffix!='.pyc':files.append(p)
    return files


def _tar_add(tar,path,name):
    info=tar.gettarinfo(str(path),arcname=name);info.mode=0o600
    info.uid=info.gid=0;info.uname=info.gname=''
    with path.open('rb') as f:tar.addfile(info,f)


def create_private_backup(root,output_dir,key_path,*,application_root=None):
    root=Path(root).resolve();output=Path(output_dir).resolve();key=_check_key(key_path)
    # Key material must never be among snapshot inputs.
    if key.is_relative_to(root):raise ValueError('backup key must be outside the vault')
    output.mkdir(parents=True,exist_ok=True,mode=0o700)
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    name='second-brain-private-'+stamp+'-'+uuid.uuid4().hex[:8]+'.tar.gz.gpg'
    archive=output/name
    with tempfile.TemporaryDirectory(prefix='.private-backup-',dir=output) as tmp:
        workspace=Path(tmp);plain=workspace/'snapshot.tar.gz'
        hashes={}
        with canonical_transaction_lock(root):
            from .memory_operation_journal import pending_records
            if pending_records(root):raise ValueError('backup blocked by pending memory operation; recover first')
            files=[(p.relative_to(root).as_posix(),p) for p in _safe_files(root)]
            if application_root is not None:
                from .repository_backup import repository_entries
                files.extend(repository_entries(root,application_root,workspace))
            for rel in DATABASES:
                p=root/rel
                if rel == task_store.DB_REL:
                    snapshot = workspace / "tasks.sqlite3.snapshot"
                    if task_store.snapshot(root, snapshot):
                        files.append((rel, snapshot))
                    continue
                if not p.exists():continue
                if p.is_symlink():raise ValueError('backup database is a symlink')
                snapshot=workspace/(p.name+'.snapshot')
                with sqlite3.connect(f'file:{p}?mode=ro',uri=True) as source,sqlite3.connect(snapshot) as target:
                    source.backup(target)
                    if target.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise ValueError('database snapshot integrity failed')
                files.append((rel,snapshot))
            with tarfile.open(plain,'w:gz',dereference=True) as tar:
                for rel,p in files:
                    hashes[rel]={'sha256':_digest(p),'bytes':p.stat().st_size}
                    _tar_add(tar,p,rel)
                manifest={'version':1,'created_at':datetime.now(timezone.utc).isoformat(),'files':hashes}
                data=json.dumps(manifest,sort_keys=True).encode();info=tarfile.TarInfo('manifest.json');info.size=len(data);info.mode=0o600
                tar.addfile(info,io.BytesIO(data))
        pending=workspace/name
        _gpg(plain,pending,key,home=workspace/'gpg')
        os.chmod(pending,0o600)
        # Round trip before publication: decrypt, verify every member, open both DB snapshots.
        restored=workspace/'verification'
        verified=restore_private_backup(pending,restored,key)
        receipt={'archive':name,'sha256':_digest(pending),'files':verified['files'],
                 'created_at':manifest['created_at'],'verified':True,
                 'raw_files':sum(p.startswith('raw/') for p in hashes),
                 'triage_state':DATABASES[0] in hashes,'encrypted':True}
        with pending.open('rb') as f:os.fsync(f.fileno())
        os.replace(pending,archive)
        receipt_file=output/'latest-verified.json';temp_receipt=workspace/'receipt.json'
        temp_receipt.write_text(json.dumps(receipt,indent=2)+'\n');temp_receipt.chmod(0o600)
        with temp_receipt.open('rb') as f:os.fsync(f.fileno())
        os.replace(temp_receipt,receipt_file)
        fd=os.open(output,os.O_RDONLY|getattr(os,'O_DIRECTORY',0));os.fsync(fd);os.close(fd)
    return receipt


def restore_private_backup(archive,target_root,key_path=None,*,passphrase=None):
    if (key_path is None) == (passphrase is None):raise ValueError("provide exactly one key source")
    if passphrase is not None and (not isinstance(passphrase,str) or len(passphrase)<32 or any(c in passphrase for c in "\r\n\0")):
        raise ValueError("invalid backup passphrase")
    archive=Path(archive);target=Path(target_root);key=_check_key(key_path) if key_path is not None else None
    if target.exists():raise ValueError('restore target must not exist')
    target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.private-restore-',dir=target.parent) as tmp:
        workspace=Path(tmp);plain=workspace/'snapshot.tar.gz';restored=workspace/'restored';restored.mkdir(mode=0o700)
        _gpg(archive,plain,key,decrypt=True,home=workspace/'gpg',passphrase=passphrase)
        try:
            with tarfile.open(plain,'r:gz') as tar:
                members=tar.getmembers();names=[m.name for m in members]
                if len(names)!=len(set(names)):raise ValueError('duplicate backup members')
                manifest=json.load(tar.extractfile('manifest.json'))
                if manifest.get('version')!=1 or set(names)!={'manifest.json',*manifest['files']}:raise ValueError('backup manifest mismatch')
                for member in members:
                    rel=PurePosixPath(member.name)
                    if not member.isfile() or rel.is_absolute() or '..' in rel.parts or '\\' in member.name:raise ValueError('unsafe backup member')
                    if member.name=='manifest.json':continue
                    p=restored/rel;p.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
                    with tar.extractfile(member) as source,p.open('xb') as destination:shutil.copyfileobj(source,destination,1024*1024)
                    p.chmod(0o600)
                    expected=manifest['files'][member.name]
                    if p.stat().st_size!=expected['bytes'] or _digest(p)!=expected['sha256']:raise ValueError('backup file integrity failed')
            for rel in DATABASES:
                p=restored/rel
                if p.exists():
                    if rel == task_store.DB_REL:
                        task_store.verify(p)
                        continue
                    with sqlite3.connect(f'file:{p}?mode=ro',uri=True) as db:
                        if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise ValueError('restored database integrity failed')
        except (tarfile.TarError,KeyError,TypeError,json.JSONDecodeError) as exc:raise ValueError('invalid encrypted backup') from exc
        os.rename(restored,target)
    return {'files':len(manifest['files']),'verified':True,'created_at':manifest['created_at']}


def prune_private_backups(output_dir,keep=1):
    """Bound daily archive growth after success; pinned restore points survive."""
    import re
    if not isinstance(keep,int) or isinstance(keep,bool) or keep<1:raise ValueError('keep must be at least one')
    directory=Path(output_dir)
    receipt=json.loads((directory/'latest-verified.json').read_text())
    latest=directory/receipt['archive']
    if not receipt.get('verified') or not latest.is_file() or _digest(latest)!=receipt['sha256']:
        raise ValueError('cannot prune without a verified latest backup')
    archives=sorted((p for p in directory.iterdir() if re.fullmatch(r'second-brain-private-\d{8}T\d{6}Z-[0-9a-f]{8}\.tar\.gz\.gpg',p.name)
                     and p.is_file() and not p.is_symlink()),reverse=True)
    removed=0
    for path in archives[keep:]:
        if path!=latest and not path.with_suffix(path.suffix+'.pin').exists():path.unlink();removed+=1
    return removed
