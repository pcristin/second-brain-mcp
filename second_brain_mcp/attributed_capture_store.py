"""Durable writer receipts for retained originals, never a rebuildable scan cache.

Only the capture writer registers evidence. A matching receipt attests to local
retention, not the truth, authority, or safety of the original's claims.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import time

from .source_connections import parse_raw_source

DB_REL = '.second-brain-state/attributed-captures.sqlite3'
MAX_BYTES = 256000


def _path(root, rel):
    root = Path(root).resolve()
    path = root/rel
    if not path.resolve().is_relative_to(root):
        raise ValueError('registry_path_escape')
    for part in (path, *path.parents):
        if part == root:
            break
        if part.is_symlink():
            raise ValueError('registry_symlink')
    return path


def _sync_directory(path):
    fd=os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)


def _schema(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS records (
            path TEXT PRIMARY KEY, content_sha256 TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL, original TEXT NOT NULL,
            registered_at REAL NOT NULL);
        CREATE VIRTUAL TABLE IF NOT EXISTS originals_fts USING fts5(path UNINDEXED, original);
    ''')


def register_record(root, evidence):
    """Fsync original, then atomically register immutable writer-bound evidence.

    Caller holds the vault mutation lock. Idempotent replay needs identical bytes
    and identity; it cannot replace an existing record or repair source tampering.
    """
    from .attributed_capture_recall import _payload
    root=Path(root).resolve()
    rel=evidence['path']
    if not isinstance(rel,str) or not re.fullmatch(r'raw/sources/capture-[a-f0-9]{64}\.md',rel):
        raise ValueError('invalid_capture_path')
    source=_path(root,rel)
    fd=os.open(source,os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd,'rb') as handle:
        raw=handle.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:
            raise ValueError('capture_source_too_large')
        digest=hashlib.sha256(raw).hexdigest()
        if digest != evidence['content_sha256']:
            raise ValueError('capture_source_changed')
        document=parse_raw_source(rel,rel,raw)
        if document is None or document.content_sha256 != evidence['payload_sha256']:
            raise ValueError('capture_payload_changed')
        # A durable receipt attests to retention, never to retrieval eligibility
        # or owner authority. Keep exact schema, projection and secret guards.
        value=_payload(document,rel,enforce_eligibility=False)
        os.fsync(handle.fileno())
    for parent in source.parents:
        _sync_directory(parent)
        if parent==root:break
    database=_path(root,DB_REL)
    database.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    _sync_directory(root)
    with closing(sqlite3.connect(database,timeout=5)) as db:
        database.chmod(0o600)
        db.execute('PRAGMA journal_mode=DELETE')
        db.execute('PRAGMA synchronous=FULL')
        _schema(db)
        db.execute('BEGIN IMMEDIATE')
        try:
            expected=(digest,document.content_sha256,value['input']['content'])
            existing=db.execute('SELECT content_sha256,payload_sha256,original FROM records WHERE path=?',(rel,)).fetchone()
            if existing is not None and existing != expected:
                raise ValueError('registered_capture_changed')
            if existing is None:
                db.execute('INSERT INTO records VALUES (?,?,?,?,?)',(rel,*expected,time.time()))
                db.execute('INSERT INTO originals_fts(path,original) VALUES (?,?)',(rel,expected[2]))
            db.commit()
        except BaseException:
            db.rollback();raise
    _sync_directory(database.parent)
    return {'registered':True,'replayed':existing is not None,'path':rel,
            'content_sha256':digest,'payload_sha256':document.content_sha256,'registry':DB_REL}


def search_records(root, terms, *, limit=100, category=None, tags=None, tag_match="and"):
    """Read bounded FTS candidates; caller validates each current original again."""
    from .taxonomy_filters import TaxonomyFilter, metadata_sql
    from .memory_taxonomy import TAXONOMY_VERSION
    selected = TaxonomyFilter.parse(category, tags, tag_match)
    database=_path(root,DB_REL)
    if not database.exists():return [],False
    terms=[str(t).casefold() for t in terms if str(t).strip()][:16]
    if not terms:return [],False
    expression=' OR '.join('"'+t.replace('"','""')+'"' for t in terms)
    cap=max(1,min(int(limit),100))
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True,timeout=.5)) as db:
        db.execute('PRAGMA query_only=ON')
        deadline=time.monotonic()+.5
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
        filter_sql, filter_values = '', []
        if selected.active:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='capture_taxonomy'").fetchone():
                return [], False
            predicate, values = metadata_sql(selected, 't.metadata')
            filter_sql = " AND EXISTS (SELECT 1 FROM capture_taxonomy t WHERE t.path=r.path AND t.content_sha256=r.content_sha256 AND t.payload_sha256=r.payload_sha256 AND t.version=? AND t.state='completed'" + predicate + ')'
            filter_values = [TAXONOMY_VERSION, *values]
        rows=db.execute('''SELECT r.path,r.content_sha256,r.payload_sha256
            FROM originals_fts f JOIN records r ON r.path=f.path
            WHERE originals_fts MATCH ?'''+filter_sql+''' ORDER BY bm25(originals_fts),r.path LIMIT ?''',
            (expression,*filter_values,cap+1)).fetchall()
    return [dict(zip(('path','content_sha256','payload_sha256'),r)) for r in rows[:cap]],len(rows)>cap


def snapshot_records(root, destination):
    """Create consistent backup DB and return the exact required source identities.

    The backup caller must retain and hash-check these originals too. A database
    snapshot alone is insufficient to restore discovery. No live state is rebuilt.
    """
    database=_path(root,DB_REL)
    if not database.exists():return []
    destination=Path(destination)
    if destination.exists():raise ValueError('snapshot_destination_exists')
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True,timeout=5)) as source:
        with closing(sqlite3.connect(destination)) as target:
            destination.chmod(0o600)
            source.backup(target)
            target.commit()
            rows=target.execute('SELECT path,content_sha256,payload_sha256 FROM records ORDER BY path').fetchall()
    return [dict(zip(('path','content_sha256','payload_sha256'),r)) for r in rows]
