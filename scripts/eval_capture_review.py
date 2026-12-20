#!/usr/bin/env python3
"""Retired experimental model-draft admission evaluator.

Historical source and receipts retain their original meaning. Replay requires the
exact historical revision recorded in that run's manifest, not today's strict
capture API. No credentials, providers or application modules are loaded here.
"""
import json


def main():
    print(json.dumps({'status':'retired','release_gate_passed':False,
        'reason':'Model-draft admission is not part of the strict explicit-purpose capture API.',
        'replacement':'scripts/eval_capture.py; scripts/eval_attributed_capture_release.py',
        'historical_source':'Retired evaluator excluded from this distribution.'}))
    return 2


if __name__=='__main__':raise SystemExit(main())
