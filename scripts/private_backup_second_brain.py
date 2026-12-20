#!/usr/bin/env python3
"""Encrypted knowledge backups. The key must be held outside the vault."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.private_backup import create_key, create_private_backup, restore_private_backup, prune_private_backups


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['init-key','create','restore'])
    parser.add_argument('--key',required=True,type=Path)
    parser.add_argument('--root',type=Path)
    parser.add_argument('--application-root',type=Path)
    parser.add_argument('--output-dir',type=Path)
    parser.add_argument('--archive',type=Path)
    parser.add_argument('--keep',type=int,default=1)
    args=parser.parse_args()
    if args.command=='init-key':
        create_key(args.key);result={'created':True}
    elif args.command=='create':
        if not args.root or not args.output_dir:parser.error('create requires --root and --output-dir')
        result=create_private_backup(args.root,args.output_dir,args.key,application_root=args.application_root)
        result['pruned']=prune_private_backups(args.output_dir,args.keep)
    else:
        if not args.root or not args.archive:parser.error('restore requires --root and --archive')
        result=restore_private_backup(args.archive,args.root,args.key)
    print(json.dumps(result,sort_keys=True))


if __name__=='__main__':main()
