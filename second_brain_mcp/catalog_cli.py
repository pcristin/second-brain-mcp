"""Local operator CLI. Normalization defaults to a saved dry-run manifest."""
from __future__ import annotations
import argparse
import json
from pathlib import Path

from .catalog_actual_evaluation import write_json
from .catalog_artifact_paths import validate_artifact_paths
from .catalog_normalization import (plan_wiki_normalization,apply_wiki_normalization,
                                    undo_wiki_normalization,seal,validate_manifest,preflight_wiki_normalization,preflight_wiki_undo)
from .catalog_capture_normalization import (plan_capture_normalization,apply_capture_normalization,
                                            undo_capture_normalization,preflight_capture_normalization,preflight_capture_undo)
from .memory_taxonomy import TAXONOMY_VERSION
from .taxonomy_catalog import CATALOG_SHA256,catalog_snapshot


def outside_repository(path):
    """Private runtime artifacts must never be written into application Git."""
    repository=Path(__file__).resolve().parents[1]
    if Path(path).resolve().is_relative_to(repository):raise ValueError('runtime_artifact_inside_application_repository')
    return Path(path)


def catalog_table():
    lines=['| Kind | ID | English | Russian | Facet | Categories | Aliases |',
           '| --- | --- | --- | --- | --- | --- | --- |']
    for kind,rows in catalog_snapshot().items():
        if kind not in {'categories','tags'}:continue
        for row in rows:
            values=[kind,row['id'],row['name_en'],row['name_ru'],row['facet'],', '.join(row['categories']),', '.join(row['aliases'])]
            lines.append('| '+' | '.join(value.replace('|','\\|') for value in values)+' |')
    return '\n'.join(lines)+'\n'


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='command',required=True)
    inspect=sub.add_parser('inspect');inspect.add_argument('--format',choices=('json','markdown'),default='markdown');inspect.add_argument('--output',type=Path)
    plan=sub.add_parser('normalize',help='Dry run: inventory wiki and registered completed sidecars')
    plan.add_argument('--root',type=Path,required=True);plan.add_argument('--output',type=Path,required=True)
    for name in ('apply','undo'):
        command=sub.add_parser(name,help='Explicitly '+name+' a saved normalization manifest')
        command.add_argument('--manifest',type=Path,required=True)
        if name=='apply':command.add_argument('--backup',type=Path,required=True)
        command.add_argument('--output',type=Path,required=True)
    args=parser.parse_args(argv)
    if args.command=='inspect':
        if args.output:validate_artifact_paths(inputs=[Path(__file__).with_name('taxonomy_catalog.json')],outputs=[args.output])
        output=catalog_table() if args.format=='markdown' else json.dumps({'version':TAXONOMY_VERSION,'catalog_sha256':CATALOG_SHA256,'catalog':catalog_snapshot()},ensure_ascii=False,indent=2)+'\n'
        if args.output:args.output.write_text(output)
        else:print(output,end='')
        return 0
    outside_repository(args.output)
    if args.command=='normalize':
        validate_artifact_paths(root=args.root,outputs=[args.output])
        manifest=seal({'schema':1,'kind':'catalog-legacy-normalization','root':str(args.root.resolve()),
                       'version':TAXONOMY_VERSION,'catalog_sha256':CATALOG_SHA256,
                       'wiki':plan_wiki_normalization(args.root),'captures':plan_capture_normalization(args.root)})
        write_json(args.output,manifest)
        print(json.dumps({'manifest_sha256':manifest['manifest_sha256'],'wiki_pages':len(manifest['wiki']['pages']),
                          'capture_rows':len(manifest['captures']['rows']),'applied':False}))
        return 0
    outside_repository(args.manifest);manifest=json.loads(args.manifest.read_bytes());root=Path(manifest['root'])
    validate_manifest(root,manifest,'catalog-legacy-normalization')
    validate_artifact_paths(root=root,inputs=[args.manifest],outputs=[args.output])
    from .vault import Vault
    from .attributed_capture_store import DB_REL,_path
    from .catalog_capture_normalization import _receipt
    import sqlite3
    from contextlib import closing
    if args.command=='apply':
        outside_repository(args.backup)
        validate_artifact_paths(root=root,inputs=[args.manifest],outputs=[args.output,args.backup,
            args.backup.with_name(args.backup.name+'.catalog-backup.json')])
    vault=Vault(root)
    with vault._canonical_mutation_lock():
        backup_paths=[];recorded_backup=None
        if manifest['captures']['rows']:
            with closing(sqlite3.connect(_path(root,DB_REL).as_uri()+'?mode=ro',uri=True)) as db:
                db.row_factory=sqlite3.Row;receipt=_receipt(db,manifest['captures']['manifest_sha256'])
                if receipt:
                    recorded_backup=Path(json.loads(receipt['backup'])['path'])
                    backup_paths=[recorded_backup,recorded_backup.with_name(recorded_backup.name+'.catalog-backup.json')]
        if args.command=='apply':
            outside_repository(args.backup)
            if recorded_backup is not None and args.backup.resolve()!=recorded_backup.resolve():
                raise ValueError('recorded_backup_identity_changed')
            if recorded_backup is None:backup_paths=[args.backup,args.backup.with_name(args.backup.name+'.catalog-backup.json')]
        writing_backup=args.command=='apply' and recorded_backup is None
        validate_artifact_paths(root=root,inputs=[args.manifest,*backup_paths] if not writing_backup else [args.manifest],
                                outputs=[args.output,*backup_paths] if writing_backup else [args.output])
        if args.command=='apply':
            preflight_wiki_normalization(root,manifest['wiki'])
            preflight_capture_normalization(root,manifest['captures'])
            wiki=apply_wiki_normalization(root,manifest['wiki'],vault=vault)
            captures=apply_capture_normalization(root,manifest['captures'],args.backup,vault=vault)
        else:
            preflight_wiki_undo(root,manifest['wiki'])
            preflight_capture_undo(root,manifest['captures'])
            captures=undo_capture_normalization(root,manifest['captures'],vault=vault) if manifest['captures']['rows'] else {'outcome':'no_changes'}
            wiki=undo_wiki_normalization(root,manifest['wiki'],vault=vault)
        write_json(args.output,{'manifest_sha256':manifest['manifest_sha256'],'wiki':wiki,'captures':captures})
    print(json.dumps({'wiki_operations':len(wiki),'captures':captures}))
    return 0
