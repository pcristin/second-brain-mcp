#!/usr/bin/env python3
"""Freeze then compare independent scope/time proofs with the previous candidate."""
import argparse
from contextlib import nullcontext
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import env_file, vault_root
from second_brain_mcp import scope_temporal, temporal_counterevidence, split_verification
from second_brain_mcp.project_catalog import canonical_json, sha256
from second_brain_mcp.read_verification import enabled
from second_brain_mcp.triage_config import TriageConfig
from second_brain_mcp.verification_context import VerificationContext
from scripts.drain_embedding_queue import load_env_file
from scripts.eval_natural_counterevidence import freeze as natural_freeze
from scripts.eval_split_verification import evaluate, implementation_hashes, write_json

BUILDERS = {'temporal_v2':temporal_counterevidence.build_plan,'scope_time_v3':scope_temporal.build_plan}


def runner_hashes():
    root=Path(__file__).resolve().parents[1]
    return {p:sha256((root/p).read_bytes()) for p in
            ('scripts/eval_scope_temporal.py','scripts/eval_natural_counterevidence.py')}


def prelabel(packet):
    digest=sha256(canonical_json({k:v for k,v in packet.items() if k!='packet_sha256'}).encode())
    if packet.get('packet_sha256')!=digest:
        raise ValueError('packet_changed')
    plans={}
    for case in packet['cases']:
        args=dict(documents=packet['documents'],claim=case['claim'],query=case['query'],
                  as_of=packet['as_of'],model='jev-1.13.0')
        plans[case['id']]={arm:builder(**args) for arm,builder in BUILDERS.items()}
    return {'packet_sha256':digest,'plans':plans,
            'implementation_hashes':{**implementation_hashes(),**runner_hashes()}}


def freeze(packet, pre, reviewers):
    return natural_freeze(packet,pre,reviewers,builders=BUILDERS,extra_hashes=runner_hashes())


def summarize(plan, receipts):
    if plan['policy']==scope_temporal.POLICY:
        return scope_temporal.summarize(plan,receipts)
    if plan['policy']==temporal_counterevidence.POLICY:
        return split_verification.summarize(plan,receipts)
    raise ValueError('unexpected_policy')


def immutable(path, value):
    if path.exists():
        if json.loads(path.read_text())!=value:
            raise ValueError('frozen_artifact_changed')
    else:
        write_json(path,value)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--packet',type=Path,required=True)
    parser.add_argument('--prelabel',type=Path,required=True)
    parser.add_argument('--labels',type=Path,nargs=2)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--root',type=Path,default=vault_root())
    parser.add_argument('--env-file',type=Path,default=env_file())
    parser.add_argument('--live',action='store_true')
    args=parser.parse_args()
    read=lambda p:json.loads(p.read_text())
    args.output.mkdir(parents=True,exist_ok=True,mode=0o700)
    if not args.labels:
        if args.live:raise ValueError('labels_required_before_calls')
        immutable(args.prelabel,prelabel(read(args.packet)))
        print(json.dumps({'prelabel':str(args.prelabel)}));return
    frozen=freeze(read(args.packet),read(args.prelabel),[read(p) for p in args.labels])
    immutable(args.output/'manifest.json',frozen)
    if not args.live:
        print(json.dumps(frozen['label_summary']));return
    load_env_file(args.env_file)
    config=TriageConfig.from_environment()
    context=VerificationContext(args.root,config,None,lambda:nullcontext(0))
    if not enabled(context) or not config.credential_fingerprint:
        raise ValueError('configured_verification_unavailable')
    report=evaluate(frozen,args.output,context,summarizer=summarize)
    report['label_summary']=frozen['label_summary']
    write_json(args.output/'results.json',report)
    print(json.dumps({k:report[k] for k in ('metrics','totals','label_summary')}))


if __name__=='__main__':main()
