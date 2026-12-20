"""Fresh semantic ranking uses metadata from the same indexed snapshot."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from second_brain_mcp.vault import Vault
from tests.second_brain_test_support import FakeOpenAIClient


class RecallSemanticMetadataTests(unittest.TestCase):
    def test_fresh_index_preserves_status_and_artifact_ranking_without_reopening_pages(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'wiki').mkdir()
            for name, kind, status in [('active', 'concept', 'active'), ('archived', 'concept', 'archived'), ('log', 'log', 'active')]:
                (root / 'wiki' / f'{name}.md').write_text(
                    f'---\ntitle: Alpha\ntype: {kind}\nstatus: {status}\n---\nAlpha note.\n')
            vault = Vault(root, openai_enabled=True, openai_client=FakeOpenAIClient(),
                          embedding_model='test-model', embedding_dimensions=3)
            vault.reindex_pending_embeddings(limit=100)
            read_text = Path.read_text
            def reject_reopening(path, *args, **kwargs):
                if path.suffix == '.md':
                    raise OSError('candidate reopening forbidden in this probe')
                return read_text(path, *args, **kwargs)
            with patch.object(Path, 'read_text', reject_reopening):
                results = vault._semantic_results_for_embedding([1.0, 0.0, 0.0], 10, query='alpha')
            self.assertEqual([item['path'] for item in results],
                             ['wiki/active.md', 'wiki/log.md', 'wiki/archived.md'])
            self.assertIn('demoted_artifact', results[1]['rank_signals'])
            self.assertIn('status', results[2]['rank_signals'])
            (root / 'wiki' / 'archived.md').write_text(
                '---\ntitle: Alpha\ntype: concept\nstatus: active\n---\nAlpha note.\n')
            refreshed = vault._semantic_results_for_embedding([1.0, 0.0, 0.0], 10, query='alpha')
            self.assertEqual(refreshed[1]['path'], 'wiki/archived.md')
            self.assertNotIn('status', refreshed[1]['rank_signals'])
