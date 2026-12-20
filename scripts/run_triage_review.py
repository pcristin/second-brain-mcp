#!/usr/bin/env python3
"""Check persisted retrospective due time and continue bounded scans."""
import argparse
from datetime import datetime,timezone
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import env_file, vault_root
from scripts.drain_embedding_queue import load_env_file
from second_brain_mcp.vault import Vault
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.triage_review import run_retrospective
from second_brain_mcp.triage_notifications import configured_owner,drain_outbox

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=vault_root())
    parser.add_argument('--env-file',type=Path,default=env_file())
    parser.add_argument('--force',action='store_true');args=parser.parse_args(argv)
    load_env_file(args.env_file);vault=Vault(args.root,write_enabled=True)
    store=TriageStore(args.root);now=datetime.now(timezone.utc)
    result=run_retrospective(vault,store,now=now,force=args.force)
    if vault.triage_config.enabled:
        from second_brain_mcp.triage_recovery import run_recovery
        from second_brain_mcp.typesafe_client import TypeSafeHttpClient
        result['recovery']=run_recovery(vault,store,TypeSafeHttpClient(model=vault.triage_config.model),now=now)
        try:result['delivery']=drain_outbox(store,owner_id=configured_owner(),now=now)
        except (ValueError,OSError):result['delivery']={'state':'owner_configuration_unavailable'}
    print(json.dumps(result));return 0

if __name__=='__main__':raise SystemExit(main())
