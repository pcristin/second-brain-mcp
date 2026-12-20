#!/usr/bin/env python3
"""Deliver ciphertext to S3-compatible storage; this does not certify off-host recovery."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.backup_s3 import upload_private_backup, validate_destination
from second_brain_mcp.backup_s3_client import ENDPOINT, REGION, create_s3_client


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-dir', required=True, type=Path)
    parser.add_argument('--state-dir', required=True, type=Path,
                        help='existing private owner directory (0700) for lock and temporary ciphertext')
    parser.add_argument('--credentials', required=True, type=Path,
                        help='private owner JSON file (0600), never an environment credential')
    parser.add_argument('--bucket', required=True)
    parser.add_argument('--prefix', default='second-brain')
    parser.add_argument('--endpoint', default=ENDPOINT)
    parser.add_argument('--region', default=REGION)
    args = parser.parse_args()
    try:
        validate_destination(args.bucket, args.prefix)
        result = upload_private_backup(args.source_dir, args.state_dir,
            bucket=args.bucket, prefix=args.prefix,
            client_factory=lambda: create_s3_client(args.credentials, endpoint=args.endpoint, region=args.region))
    except Exception:
        # SDK errors and filesystem paths may contain credentials: never echo them.
        print(json.dumps({'status': 'upload_failed', 'remote_verified': False,
                          'recovery_verified': False, 'cleanup_performed': 'unknown'}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0 if result['status'] == 'remote_verified' else 2


if __name__ == '__main__':
    sys.exit(main())
