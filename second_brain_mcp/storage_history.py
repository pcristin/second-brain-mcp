"""Deduplicate immutable recovery blobs without changing paths or manifest format."""
import hashlib
import os
from pathlib import Path
import uuid
from .memory_operation_journal import _safe_relative_path, _fsync_directory, _write_atomic
from .vault_updates import canonical_transaction_lock

CACHE='.second-brain-cache/history-dedup'


def _hash(path):
    h=hashlib.sha256()
    with path.open('rb') as handle:
        for block in iter(lambda:handle.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def remember_blob(root,path,digest):
    cache=_safe_relative_path(root,CACHE+'/'+digest)
    cache.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    _write_atomic(cache,path.relative_to(root).as_posix().encode(),mode=0o600)


def link_existing_blob(root,target,data):
    """Cache is only a hint; verify canonical location and exact bytes before linking."""
    root=Path(root);digest=hashlib.sha256(data).hexdigest()
    try:
        cache=_safe_relative_path(root,CACHE+'/'+digest)
        relative=cache.read_text()
        if not relative.startswith('raw/memory-operations/') or not relative.endswith('.bin'):return False
        source=_safe_relative_path(root,relative)
        if source.is_file() and source.read_bytes()==data:
            os.link(source,target,follow_symlinks=False);_fsync_directory(target.parent);return True
    except (OSError,ValueError,UnicodeError):pass
    return False


def deduplicate_history(root):
    root=Path(root).resolve();seen={};linked=0;before={};after={};logical=0
    with canonical_transaction_lock(root):
        history=_safe_relative_path(root,'raw/memory-operations')
        for path in sorted(history.rglob('*.bin')):
            _safe_relative_path(root,path.relative_to(root).as_posix())
            info=path.stat();before[(info.st_dev,info.st_ino)]=info.st_blocks*512
            logical+=info.st_size;digest=_hash(path);first=seen.get(digest)
            if first is None:
                seen[digest]=path;remember_blob(root,path,digest)
            elif (info.st_dev,info.st_ino)!=(first.stat().st_dev,first.stat().st_ino):
                # Recheck exact bytes, even though hashes match.
                if path.read_bytes()!=first.read_bytes():raise ValueError('history digest collision')
                temporary=path.with_name('.dedup-'+uuid.uuid4().hex)
                try:
                    os.link(first,temporary,follow_symlinks=False);os.replace(temporary,path)
                    _fsync_directory(path.parent);linked+=1
                finally:temporary.unlink(missing_ok=True)
            info=path.stat();after[(info.st_dev,info.st_ino)]=info.st_blocks*512
    return {'linked':linked,'logical_bytes':logical,'allocated_before':sum(before.values()),
            'allocated_after':sum(after.values()),'saved_bytes':sum(before.values())-sum(after.values())}
