"""Assert actual provider input, including upgrades from the old labelled cache."""
import hashlib
import sqlite3

from triage_test_support import GitVaultTestCase
from second_brain_mcp.embeddings import OpenAIHttpClient
from second_brain_mcp.vault import Vault


class RecordingClient(OpenAIHttpClient):
    def __init__(self):
        super().__init__(api_key='fixture')
        self.payloads = []

    def _post_json(self, url, payload, timeout_seconds=None):
        self.payloads.append(payload)
        return {'data': [{'embedding': [1.] + [0.] * (payload['dimensions'] - 1)}]}


class TaxonomyEmbeddingPayloadTests(GitVaultTestCase):
    def recipe(self):
        return self.write('wiki/recipe.md', '---\ntitle: Шашлык\ntype: idea\n'
                          'categories_json: ["recipes"]\ntags_json: ["lamb"]\n'
                          '---\n# Шашлык\nМясо и лук.\n')

    def test_pending_and_full_refresh_send_the_exact_hashed_taxonomy_input(self):
        self.recipe()
        for method in ('reindex_pending_embeddings', 'reindex_embeddings'):
            with self.subTest(method=method):
                client = RecordingClient()
                vault = Vault(self.root, openai_enabled=True, openai_client=client)
                vault.rebuild_retrieval_index()
                with sqlite3.connect(vault._retrieval_db_path()) as conn:
                    conn.execute('DELETE FROM chunk_embeddings')
                result = getattr(vault, method)()
                self.assertEqual(result['updated'], 1)
                sent = client.payloads[0]['input']
                self.assertIn('recipes', sent)
                self.assertIn('lamb', sent)
                self.assertIn('рецепты', sent)
                with sqlite3.connect(vault._retrieval_db_path()) as conn:
                    expected = conn.execute('SELECT embedding_hash FROM chunks').fetchone()[0]
                self.assertEqual(hashlib.sha256(sent.encode()).hexdigest(), expected)

    def test_upgrade_replaces_wrong_old_labelled_vectors_and_reuses_unlabelled(self):
        self.recipe()
        self.write('wiki/plain.md', '# Plain\nLegacy body.\n')
        client = RecordingClient()
        vault = Vault(self.root, openai_enabled=True, openai_client=client)
        vault.reindex_embeddings()
        with sqlite3.connect(vault._retrieval_db_path()) as conn:
            row = conn.execute('SELECT chunk_id FROM chunks WHERE path = ?', ('wiki/recipe.md',)).fetchone()
            old_input = 'Шашлык\nШашлык\nМясо и лук.\nlamb recipe recipes recipies cooking'
            old_hash = hashlib.sha256(old_input.encode()).hexdigest()
            conn.execute('UPDATE chunks SET embedding_hash = ? WHERE chunk_id = ?', (old_hash, row[0]))
            conn.execute('UPDATE chunk_embeddings SET content_hash = ? WHERE chunk_id = ?', (old_hash, row[0]))
            conn.execute("UPDATE index_metadata SET value = '3' WHERE key = 'retrieval_policy_version'")
        client.payloads.clear()
        result = vault.reindex_pending_embeddings()
        self.assertEqual(result['updated'], 1)
        self.assertIn('Subjects:', client.payloads[0]['input'])
        self.assertNotIn('Legacy body.', client.payloads[0]['input'])


    def test_catalog_version_invalidates_index_but_alias_text_is_actual_embedding_input(self):
        from second_brain_mcp.vault_support import RETRIEVAL_POLICY_VERSION
        from second_brain_mcp.memory_taxonomy import TAXONOMY_VERSION
        self.assertIn(TAXONOMY_VERSION, RETRIEVAL_POLICY_VERSION)
        self.write('wiki/diligence.md', '---\ntitle: Analysis\ntags_json: ["due-diligence"]\n---\nRetained evidence.\n')
        client = RecordingClient(); vault = Vault(self.root, openai_enabled=True, openai_client=client)
        vault.reindex_embeddings()
        sent = client.payloads[0]['input']
        self.assertIn('комплексная проверка', sent)
        self.assertNotIn(TAXONOMY_VERSION, sent)
        with sqlite3.connect(vault._retrieval_db_path()) as conn:
            expected = conn.execute('SELECT embedding_hash FROM chunks').fetchone()[0]
        self.assertEqual(hashlib.sha256(sent.encode()).hexdigest(), expected)
