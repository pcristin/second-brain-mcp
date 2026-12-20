#!/usr/bin/env python3
"""Advance queued project verification within the existing shared provider budget."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.vault import Vault
from second_brain_mcp.project_state_worker import advance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--max-batches', type=int, default=4)
    args = parser.parse_args()
    print(json.dumps(advance(Vault(args.root), max_batches=args.max_batches)))


if __name__ == '__main__':
    main()
