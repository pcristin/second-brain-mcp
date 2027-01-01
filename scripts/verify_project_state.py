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
    parser.add_argument('--env-file', type=Path,
                        help='Trusted settings file. Exported variables take precedence.')
    parser.add_argument('--max-batches', type=int, default=4)
    args = parser.parse_args()
    if args.env_file is not None:
        from scripts.drain_embedding_queue import load_env_file
        try:
            if not args.env_file.is_file():
                parser.error('expected a readable settings file')
            load_env_file(args.env_file)
        except (OSError, ValueError):
            parser.error('could not load settings file')
    print(json.dumps(advance(Vault(args.root), max_batches=args.max_batches)))


if __name__ == '__main__':
    main()
