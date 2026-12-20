#!/usr/bin/env python3
"""Archive resolved reviews and deduplicate immutable operation blobs."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.storage_maintenance import maintain_storage

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',required=True,type=Path)
    args=parser.parse_args()
    print(json.dumps(maintain_storage(args.root),sort_keys=True))
