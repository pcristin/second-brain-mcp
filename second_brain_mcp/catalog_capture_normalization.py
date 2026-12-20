"""Transactional legacy sidecar normalization; never reclassifies originals.

Old rows and writer receipts remain intact. New projections carry explicit
legacy-normalization provenance and zero new classifier passage results.
"""
from __future__ import annotations
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from .attributed_capture_store import DB_REL, _path
from .catalog_actual_evaluation import encoded, sha, write_json
from .catalog_normalization import legacy_decision, seal, validate_manifest
from .memory_taxonomy import TAXONOMY_VERSION
from .taxonomy_catalog import CATALOG_SHA256

KEY=('path','content_sha256','version','model')
WHERE='path=? AND content_sha256=? AND version=? AND model=?'
RECEIPTS='catalog_normalization_receipts'


def _key(row):return tuple(row[k] for k in KEY)


def _one(db,row):
    value=db.execute('SELECT * FROM capture_taxonomy WHERE '+WHERE,_key(row)).fetchone()
    return dict(value) if value else None


def _receipt_record(db,path):
    value=db.execute('SELECT * FROM records WHERE path=?',(path,)).fetchone()
    return dict(value) if value else None


def _projection(before):
    metadata=json.loads(before['metadata']);decision=legacy_decision(metadata)
    aftermeta={**metadata,**decision['labels'],'_normalization':{
        'kind':'legacy-normalization','source_version':before['version'],'source_model':before['model'],
        'source_record_sha256':sha(encoded(before)),'catalog_sha256':CATALOG_SHA256}}
    # Retain any historical alternate representation consistently.
    for kind in ('categories','tags'):
        if kind+'_json' in aftermeta:aftermeta[kind+'_json']=json.dumps(decision['labels'][kind],ensure_ascii=False)
    after={**before,'version':TAXONOMY_VERSION,'metadata':encoded(aftermeta).decode(),
           'progress':'[]','lease':'','attempts':0,'not_before':0.0}
    return after,decision


def _check(root,db,rows,*,applied=False):
    for row in rows:
        expected,decision=_projection(row['before'])
        if (expected!=row['after'] or decision['labels']!=row['labels']
            or sha(encoded(expected))!=row['after_sha256']):raise ValueError('invalid_legacy_projection')
        columns={r[1] for r in db.execute('PRAGMA table_info(capture_taxonomy)')}
        if set(row['after'])!=columns:raise ValueError('invalid_projection_columns')
        source=_path(root,row['before']['path']).read_bytes()
        if sha(source)!=row['before']['content_sha256']:raise ValueError('capture_source_changed')
        record=_receipt_record(db,row['before']['path'])
        if sha(encoded(record))!=row['record_sha256']:raise ValueError('capture_receipt_changed')
        before=_one(db,row['before'])
        if sha(encoded(before))!=row['before_sha256']:raise ValueError('legacy_record_changed')
        after=_one(db,row['after'])
        if applied:
            if sha(encoded(after))!=row['after_sha256']:raise ValueError('normalized_record_changed')
            labels=[tuple(r) for r in db.execute('SELECT label,kind FROM capture_taxonomy_labels WHERE '+WHERE+' ORDER BY kind,label',_key(row['after']))]
            expected=sorted((label,kind) for kind,values in row['labels'].items() for label in values)
            if sorted(labels)!=expected:raise ValueError('normalized_labels_changed')
        elif after is not None:raise ValueError('current_version_already_exists')


def plan_capture_normalization(root):
    root=Path(root).resolve();database=_path(root,DB_REL);rows=[]
    if database.exists():
        with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as db:
            db.row_factory=sqlite3.Row
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='capture_taxonomy'").fetchone():
                selected=set()
                for source in db.execute("SELECT * FROM capture_taxonomy WHERE state='completed' AND version!=? ORDER BY updated DESC,version DESC,path,model",(TAXONOMY_VERSION,)).fetchall():
                    before=dict(source);key=(before['path'],before['content_sha256'],before['model'])
                    if key in selected:continue
                    selected.add(key)
                    after={**before,'version':TAXONOMY_VERSION}
                    if _one(db,after) is not None:continue
                    record=_receipt_record(db,before['path'])
                    if not record or any(record[k]!=before[k] for k in ('content_sha256','payload_sha256')):
                        raise ValueError('unregistered_capture')
                    if sha(_path(root,before['path']).read_bytes())!=before['content_sha256']:raise ValueError('capture_source_changed')
                    after,decision=_projection(before)
                    rows.append({'before':before,'after':after,'before_sha256':sha(encoded(before)),
                                 'after_sha256':sha(encoded(after)),'record_sha256':sha(encoded(record)),**decision})
    return seal({'schema':1,'kind':'capture-legacy-normalization','root':str(root),
                 'version':TAXONOMY_VERSION,'catalog_sha256':CATALOG_SHA256,'rows':rows})


def _receipt(db,digest):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name=?",(RECEIPTS,)).fetchone():return None
    value=db.execute('SELECT * FROM '+RECEIPTS+' WHERE manifest_sha256=?',(digest,)).fetchone()
    return dict(value) if value else None


def _backup(db,destination,manifest_sha256):
    destination=Path(destination);receipt_path=destination.with_name(destination.name+'.catalog-backup.json')
    if destination.exists():
        if not receipt_path.exists():raise ValueError('backup_destination_exists')
        receipt=json.loads(receipt_path.read_bytes())
        if (receipt.get('manifest_sha256')!=manifest_sha256 or receipt.get('path')!=str(destination.resolve())
            or receipt.get('sha256')!=sha(destination.read_bytes())):raise ValueError('backup_receipt_mismatch')
        return receipt
    destination.parent.mkdir(parents=True,exist_ok=True)
    try:
        with closing(sqlite3.connect(destination)) as target:
            destination.chmod(0o600);db.backup(target);target.commit()
    except BaseException:
        destination.unlink(missing_ok=True);raise
    receipt={'path':str(destination.resolve()),'sha256':sha(destination.read_bytes()),'manifest_sha256':manifest_sha256}
    write_json(receipt_path,receipt)
    return receipt


def preflight_capture_normalization(root,manifest):
    root=Path(root).resolve();validate_manifest(root,manifest,'capture-legacy-normalization')
    if not manifest['rows']:return
    with closing(sqlite3.connect(_path(root,DB_REL).as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory=sqlite3.Row
        prior=_receipt(db,manifest['manifest_sha256'])
        if prior and prior['state']!='applied':raise ValueError('normalization_was_undone')
        _check(root,db,manifest['rows'],applied=bool(prior))


def preflight_capture_undo(root,manifest):
    root=Path(root).resolve();validate_manifest(root,manifest,'capture-legacy-normalization')
    if not manifest['rows']:return
    with closing(sqlite3.connect(_path(root,DB_REL).as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory=sqlite3.Row;receipt=_receipt(db,manifest['manifest_sha256'])
        if not receipt:return {'outcome':'not_applied'}
        if receipt['state']=='undone':return {'outcome':'already_undone'}
        if receipt['state']!='applied':raise ValueError('invalid_normalization_receipt_state')
        _check(root,db,manifest['rows'],applied=True)


def apply_capture_normalization(root,manifest,backup,*,vault=None):
    """Atomic insertion plus durable receipt, after lock-bound preflight and backup."""
    from .vault import Vault
    root=Path(root).resolve();validate_manifest(root,manifest,'capture-legacy-normalization')
    from .catalog_artifact_paths import validate_artifact_paths
    backup=Path(backup)
    validate_artifact_paths(root=root,inputs=[_path(root,DB_REL)],
        outputs=[backup,backup.with_name(backup.name+'.catalog-backup.json')])
    if not manifest['rows']:return {'outcome':'no_changes','inserted':0}
    vault=vault or Vault(root)
    with vault._canonical_mutation_lock(),closing(sqlite3.connect(_path(root,DB_REL))) as db:
        db.row_factory=sqlite3.Row
        prior=_receipt(db,manifest['manifest_sha256'])
        if prior:
            if prior['state']!='applied':raise ValueError('normalization_was_undone')
            _check(root,db,manifest['rows'],applied=True)
            return {'outcome':'already_applied','inserted':len(manifest['rows']),'backup':json.loads(prior['backup'])}
        _check(root,db,manifest['rows']);backup_receipt=_backup(db,backup,manifest['manifest_sha256'])
        db.execute('BEGIN IMMEDIATE')
        try:
            _check(root,db,manifest['rows'])
            db.execute('CREATE TABLE IF NOT EXISTS '+RECEIPTS+' (manifest_sha256 TEXT PRIMARY KEY,state TEXT NOT NULL,backup TEXT NOT NULL)')
            for row in manifest['rows']:
                after=row['after']; columns=list(after)
                db.execute('INSERT INTO capture_taxonomy ('+','.join(columns)+') VALUES ('+','.join('?' for _ in columns)+')',tuple(after[k] for k in columns))
                for kind,values in row['labels'].items():
                    for label in values:db.execute('INSERT INTO capture_taxonomy_labels VALUES (?,?,?,?,?,?)',(*_key(after),label,kind))
            db.execute('INSERT INTO '+RECEIPTS+' VALUES (?,?,?)',(manifest['manifest_sha256'],'applied',encoded(backup_receipt).decode()))
            db.commit()
        except BaseException:db.rollback();raise
    return {'outcome':'applied','inserted':len(manifest['rows']),'backup':backup_receipt}


def undo_capture_normalization(root,manifest,*,vault=None):
    """Delete only exact inserted projections, guarded by same-transaction receipt."""
    from .vault import Vault
    root=Path(root).resolve();validate_manifest(root,manifest,'capture-legacy-normalization');vault=vault or Vault(root)
    with vault._canonical_mutation_lock(),closing(sqlite3.connect(_path(root,DB_REL))) as db:
        db.row_factory=sqlite3.Row;db.execute('BEGIN IMMEDIATE')
        try:
            receipt=_receipt(db,manifest['manifest_sha256'])
            if not receipt:
                db.rollback();return {'outcome':'not_applied','deleted':0}
            if receipt['state']=='undone':db.rollback();return {'outcome':'already_undone'}
            _check(root,db,manifest['rows'],applied=True)
            for row in manifest['rows']:
                db.execute('DELETE FROM capture_taxonomy_labels WHERE '+WHERE,_key(row['after']))
                db.execute('DELETE FROM capture_taxonomy WHERE '+WHERE,_key(row['after']))
            db.execute('UPDATE '+RECEIPTS+" SET state='undone' WHERE manifest_sha256=?",(manifest['manifest_sha256'],));db.commit()
        except BaseException:db.rollback();raise
    return {'outcome':'undone','deleted':len(manifest['rows'])}
