#!/usr/bin/env python3
"""Run a fixed, synthetic multilingual subject-label evaluation with actual Jev.

This prints a report and never enables automatic classification or mutates a vault.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.taxonomy_evaluation import evaluate_case, summarize_evaluation
from second_brain_mcp.typesafe_client import TypeSafeHttpClient


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases', type=Path, default=Path(__file__).resolve().parents[1]/'tests/fixtures/memory-taxonomy-cases.json')
    parser.add_argument('--actual-manifest', type=Path)
    parser.add_argument('--expected-sha256', help='Required immutable actual reference digest')
    parser.add_argument('--root', type=Path, help='Local evidence vault for actual evaluation')
    parser.add_argument('--cache', type=Path, help='Private per-passage checkpoint directory')
    parser.add_argument('--question-limit', type=int, default=16)
    parser.add_argument('--redact-numbers-id', type=int, action='append', default=[])
    parser.add_argument('--import-operator-cache', type=Path,
                        help='Explicitly adopt operator v2 checkpoints run on these same frozen manifest bytes')
    parser.add_argument('--cache-only', action='store_true', help='Never make provider requests')
    parser.add_argument('--env-file', type=Path)
    parser.add_argument('--model', default='jev-1.14.0')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    from second_brain_mcp.catalog_cli import outside_repository
    outside_repository(args.output)
    from second_brain_mcp.catalog_artifact_paths import validate_artifact_paths
    validate_artifact_paths(root=args.root,inputs=[args.actual_manifest or args.cases,args.env_file,args.import_operator_cache],
                            outputs=[args.output],directories=[args.cache])
    if args.actual_manifest:
        if not all((args.expected_sha256,args.root,args.cache)):
            parser.error('actual evaluation requires --expected-sha256, --root and --cache')
        outside_repository(args.actual_manifest); outside_repository(args.cache)
        from second_brain_mcp.catalog_actual_evaluation import evaluate_manifest, write_json
        if args.env_file:
            from scripts.drain_embedding_queue import load_env_file
            load_env_file(args.env_file)
        client=TypeSafeHttpClient(model=args.model, timeout_seconds=30)
        report=evaluate_manifest(args.root,args.actual_manifest,args.expected_sha256,client,args.cache,
                question_limit=args.question_limit,redact_ids=args.redact_numbers_id,
                operator_cache=args.import_operator_cache,cache_only=args.cache_only)
        write_json(args.output,report)
        print(json.dumps({k:v for k,v in report.items() if k!='rows'}))
        return 0 if report['complete'] else 1
    if args.cache_only: parser.error('--cache-only requires --actual-manifest')
    if args.env_file:
        from scripts.drain_embedding_queue import load_env_file
        load_env_file(args.env_file)
    raw = args.cases.read_bytes(); cases = json.loads(raw)
    client = TypeSafeHttpClient(model=args.model, timeout_seconds=30)
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(lambda case: evaluate_case(client, case), cases))
    report = {**summarize_evaluation(rows, client.model), 'corpus_sha256': hashlib.sha256(raw).hexdigest(),
              'evidence_kind': 'synthetic_prelabelled_live_provider', 'rows': rows}
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({k: v for k, v in report.items() if k != 'rows'}))
    return 0 if report['valid'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
