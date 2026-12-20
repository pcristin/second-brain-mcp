#!/usr/bin/env python3
"""Mandatory recurring regression gate for attributed and strict-API capture.

Both corpora run against one frozen exported source tree, with separate receipts.
After their initial independent use, release reruns are regression evidence, not
new blind evaluations. A missing summary or either failing corpus fails the gate.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

CORPORA = (
    ('attributed_regression','attributed_capture_holdout.jsonl'),
    ('strict_api_migration','capture_api_migration_holdout.jsonl'),
)


def main():
    root=Path(__file__).resolve().parents[1]
    runner=root/'scripts/eval_attributed_capture.py'
    failed=False
    with tempfile.TemporaryDirectory(prefix='attributed-release-') as temporary:
        directory=Path(temporary);manifest=directory/'candidate.json'
        subprocess.run([sys.executable,str(runner),'--freeze-only',str(manifest)],
                       cwd=root,check=True,capture_output=True)
        for name,corpus in CORPORA:
            output=directory/name
            result=subprocess.run([sys.executable,str(runner),'--candidate-manifest',str(manifest),
                '--corpus',str(root/'tests/evals'/corpus),'--output',str(output)],
                cwd=root,text=True,capture_output=True)
            print(json.dumps({'suite':name,'stdout':result.stdout,'exit_code':result.returncode}))
            summary_path=output/'summary.json'
            summary=json.loads(summary_path.read_text()) if summary_path.is_file() else {}
            passed=(result.returncode==0 and summary.get('passes_gate') is True
                    and summary.get('cases',0)>0 and summary.get('passed')==summary.get('cases')
                    and summary.get('operational_errors')==0)
            failed=failed or not passed
            print(json.dumps({'suite':name,'passed':passed,**{key:summary.get(key) for key in
                  ('cases','corpus_sha256','candidate_manifest_sha256','receipts')}}))
            if not passed:
                for filename in summary.get('receipts',{}):
                    item=json.loads((output/filename).read_text())
                    if not item.get('passed'):
                        print(json.dumps({'suite':name,**{key:item.get(key) for key in
                                          ('id','operational_error','checks')}}))
                if result.stderr:print(result.stderr,file=sys.stderr)
    return int(failed)


if __name__=='__main__':raise SystemExit(main())
