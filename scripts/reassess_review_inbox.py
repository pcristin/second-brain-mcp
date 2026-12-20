#!/usr/bin/env python3
"""Explicitly assess original inbox tasks with Jev; preserve uncertain tasks."""
import argparse
from datetime import datetime,timezone
import json
import sys
import time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import vault_root
from scripts.drain_embedding_queue import load_env_file
from second_brain_mcp.vault import Vault
from second_brain_mcp.reviews import review_items
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.typesafe_client import TypeSafeHttpClient
from second_brain_mcp.triage_inbox_resolution import assess_inbox_review

def assess_with_retries(vault,store,client,review_id,*,apply):
    for attempt in range(3):
        result=assess_inbox_review(vault,store,client,review_id,now=datetime.now(timezone.utc),apply=apply)
        if result['status']!='provider_unavailable' or result.get('reason') not in {'invalid_response','transient','rate_limit'}:return result
        if attempt<2:time.sleep(30*2**attempt)
    return result

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=vault_root())
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args();load_env_file(args.root/'.env.local')
    vault=Vault(args.root,write_enabled=args.apply);store=TriageStore(args.root)
    client=TypeSafeHttpClient(model=vault.triage_config.model);store.configure_budget(vault.triage_config.token_budget,datetime.now(timezone.utc))
    items=review_items((args.root/'reviews/inbox.md').read_text(),default_status='unresolved')
    for item in items:
        if item['status']!='unresolved' or item['title'].startswith('Triage verification:'):continue
        result=assess_with_retries(vault,store,client,item['review_id'],apply=args.apply)
        print(json.dumps({'review_id':item['review_id'],**result}),flush=True)
        if result['status']=='budget_deferred' or (result['status']=='provider_unavailable' and result.get('reason') in {'auth','not_configured','redirect'}):break
    return 0

if __name__=='__main__':raise SystemExit(main())
