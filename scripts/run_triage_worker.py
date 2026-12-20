#!/usr/bin/env python3
"""Run the independent immediate classification worker."""
import argparse
import json
import os
import sys
import sqlite3
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import env_file, vault_root
from scripts.drain_embedding_queue import load_env_file
from second_brain_mcp.vault import Vault
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.triage_worker import TriageWorker
from second_brain_mcp.typesafe_client import TypeSafeHttpClient
from second_brain_mcp.triage_config import TriageConfig

def read_triage_config(path):
    if path.is_file():
        for line in path.read_text().splitlines():
            key,sep,value=line.partition('=');key=key.strip()
            if sep and (key.startswith('SECOND_BRAIN_TRIAGE_') or key in {'TYPESAFE_API_KEY','TYPESAFE_AI_API_KEY'}):os.environ[key]=value.strip().strip('\"\'')
    return TriageConfig.from_environment()

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=vault_root())
    parser.add_argument('--env-file',type=Path,default=env_file())
    parser.add_argument('--once',action='store_true');args=parser.parse_args(argv)
    load_env_file(args.env_file)
    vault=Vault(args.root,write_enabled=True)
    try:
        worker=TriageWorker(vault,TriageStore(args.root),TypeSafeHttpClient(model=vault.triage_config.model),vault.triage_config)
        worker.config_reader=lambda:read_triage_config(args.env_file)
        if args.once:
            print(json.dumps(worker.run_once()));return 0
        worker.run_forever();return 0
    except sqlite3.DatabaseError as exc:
        code=getattr(exc,'sqlite_errorcode',0) & 0xff
        if code not in {sqlite3.SQLITE_CORRUPT,sqlite3.SQLITE_NOTADB}:raise
        # EX_CONFIG stops systemd retries. Keep the ledger intact for recovery.
        print(json.dumps({'error':'triage_database_corrupt','sqlite_code':code,
                          'action':'preserve ledger and recover offline'}),file=sys.stderr)
        return 78

if __name__=='__main__':raise SystemExit(main())
