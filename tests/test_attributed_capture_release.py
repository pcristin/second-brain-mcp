"""Both retained corpora are mandatory release regressions, not fresh blind runs."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from scripts import eval_attributed_capture_release as gate


class AttributedReleaseGateTests(unittest.TestCase):
    def run_gate(self, failing='', missing=''):
        calls=[]
        def run(command,**kwargs):
            calls.append(command)
            if '--freeze-only' in command:
                Path(command[-1]).write_text('{}')
                return SimpleNamespace(returncode=0,stdout='',stderr='')
            corpus=Path(command[command.index('--corpus')+1]).name
            output=Path(command[command.index('--output')+1]);output.mkdir()
            if corpus!=missing:
                (output/'summary.json').write_text(json.dumps({'corpus_sha256':'fixture',
                'candidate_manifest_sha256':'fixture','receipts':{},'cases':1,'passed':int(corpus!=failing),
                'operational_errors':0,'passes_gate':corpus!=failing}))
            return SimpleNamespace(returncode=int(corpus==failing),stdout='fixture summary',stderr='')
        out=io.StringIO()
        with patch.object(gate.subprocess,'run',side_effect=run),redirect_stdout(out):
            code=gate.main()
        return code,calls,out.getvalue()

    def test_both_corpora_are_mandatory_under_one_source_freeze(self):
        code,calls,output=self.run_gate()
        self.assertEqual(code,0)
        self.assertEqual(len(calls),3)
        corpus_names={Path(c[c.index('--corpus')+1]).name for c in calls if '--corpus' in c}
        self.assertEqual(corpus_names,{'attributed_capture_holdout.jsonl','capture_api_migration_holdout.jsonl'})
        self.assertIn('strict_api_migration',output)
        self.assertIn('attributed_regression',output)

    def test_either_corpus_failure_fails_combined_release_gate(self):
        for corpus in ('attributed_capture_holdout.jsonl','capture_api_migration_holdout.jsonl'):
            with self.subTest(corpus=corpus):
                code,calls,_=self.run_gate(corpus)
                self.assertNotEqual(code,0)
                self.assertEqual(len(calls),3)

    def test_zero_exit_without_one_summary_still_fails(self):
        code,calls,_=self.run_gate(missing='capture_api_migration_holdout.jsonl')
        self.assertNotEqual(code,0)
        self.assertEqual(len(calls),3)
