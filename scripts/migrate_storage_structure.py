#!/usr/bin/env python3
"""Preview/apply deterministic canonical storage maintenance in recoverable batches."""
import argparse
import json
from pathlib import Path
import sys
import uuid
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.storage_migration import plan_storage
from second_brain_mcp.memory_operations import apply_operation
from second_brain_mcp.memory_operation_validation import prepare_changes
from second_brain_mcp.frontmatter import parse_frontmatter
from second_brain_mcp.temporal_selection import normalize_path_list


def migrate(root,apply=False,*,config=None):
    changes,stats=plan_storage(root,config=config)
    # Validate every planned path before committing the first batch.
    for change in changes:prepare_changes(root,[change],operation_kind='gardening')
    batches=[];current=[];size=0
    # Keep each catalog's new parts and parent together (planner emits them consecutively).
    roots={c.path:c.path for c in changes}
    def group_root(path):
        while roots[path]!=path:path=roots[path]
        return path
    for change in changes:
        meta=parse_frontmatter(change.after.decode()) or {}
        for predecessor in normalize_path_list(meta.get('supersedes')):
            if predecessor in roots:roots[group_root(predecessor)]=group_root(change.path)
    groups={}
    for change in changes:
        if '-part-' in change.path and change.expected_sha256 is None:
            parent=change.path.rsplit('-part-',1)[0]+'.md'
        else:parent=group_root(change.path)
        groups.setdefault(parent,[]).append(change)
    for group in groups.values():
        amount=sum(len(c.after) for c in group)
        if amount>900000 or len(group)>100:raise ValueError('migration group too large')
        if current and (size+amount>900000 or len(current)+len(group)>100):
            batches.append(current);current=[];size=0
        current.extend(group);size+=amount
    if current:batches.append(current)
    results=[]
    if apply:
        for batch in batches:
            result=apply_operation(root,operation_id='storage-migration-'+uuid.uuid4().hex,
                kind='gardening',changes=batch,metadata={'reason':'owner-approved evidence-preserving storage migration'})
            results.append(result)
            if result['outcome']!='applied':raise ValueError('migration conflict; committed batches remain recoverable')
    return {**stats,'batches':len(batches),'applied':apply,'operations':results}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',required=True,type=Path)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--config', type=Path, help='Private JSON with project aliases and optional replacement policy')
    args = parser.parse_args()
    config = json.loads(args.config.read_text()) if args.config else {}
    print(json.dumps(migrate(args.root, args.apply, config=config), indent=2))
