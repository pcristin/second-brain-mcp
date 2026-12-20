#!/usr/bin/env python3
"""Prepare a local ciphertext bundle; this does not provide off-host protection."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.backup_export import export_private_backup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-dir', required=True, type=Path)
    parser.add_argument('--destination', required=True, type=Path,
                        help='new bundle directory; parent must already exist')
    args = parser.parse_args()
    try:
        result = export_private_backup(args.source_dir, args.destination)
    except (ValueError, OSError) as exc:
        parser.exit(1, f'Ciphertext export failed: {exc}\n')
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
