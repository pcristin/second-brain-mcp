from pathlib import Path
import tempfile
import unittest

from scripts.eval_corpus import evaluation_path


class EvaluationPathTests(unittest.TestCase):
    def test_relative_custom_case_file_keeps_caller_directory_fallback(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            working, vault = base/'working', base/'vault'
            working.mkdir()
            vault.mkdir()
            custom = working/'custom.jsonl'
            custom.write_text('{}\n')
            import os
            previous = Path.cwd()
            try:
                os.chdir(working)
                self.assertEqual(evaluation_path(vault, Path('custom.jsonl')), custom)
                (vault/'custom.jsonl').write_text('{"explicit":true}\n')
                self.assertEqual(evaluation_path(vault, Path('custom.jsonl')), vault/'custom.jsonl')
            finally:
                os.chdir(previous)

    def test_bundled_default_remains_available_outside_application_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = evaluation_path(Path(temporary), Path('tests/evals/recall_cases.jsonl'))
            self.assertTrue(path.is_file())
