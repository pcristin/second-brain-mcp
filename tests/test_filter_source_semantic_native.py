"""Provider-free integration checks for filtered semantic, original and SDK lanes."""
import unittest
from pathlib import Path
import tempfile
from mcp import Client
from second_brain_mcp.mcp_adapter import create_sdk_server
from second_brain_mcp.vault import Vault
from second_brain_mcp.taxonomy_filters import FILTER_TOOLS
from tests.second_brain_test_support import FakeOpenAIClient
import test_capture_taxonomy as capture_support


class SourceFilterTests(unittest.TestCase):
    setUp = capture_support.CaptureTaxonomyTests.setUp
    git = capture_support.CaptureTaxonomyTests.git
    retain = capture_support.CaptureTaxonomyTests.retain
    find = capture_support.CaptureTaxonomyTests.find
    ignore_raw = capture_support.CaptureTaxonomyTests.ignore_raw
    evidence = capture_support.CaptureTaxonomyTests.evidence
    setup_taxonomy = capture_support.CaptureTaxonomyTests.setup_taxonomy
    record = capture_support.CaptureTaxonomyTests.record
    run_job = capture_support.CaptureTaxonomyTests.run_job

    def test_exact_sidecar_filters_all_source_lanes(self):
        self.setup_taxonomy()
        path = self.record('Lamb oven needle supporting original.')
        self.run_job()
        unlabeled = self.record('Lamb oven needle unlabeled original.')
        got = self.vault.recall_context('needle', tags=['lamb', 'oven'], include_semantic=False)
        self.assertEqual([i['path'] for i in got['attributed_context']], [path])
        self.assertEqual([i['path'] for i in self.vault.search_sources('needle', tags=['lamb', 'oven'])], [path])
        (self.root/path).write_bytes((self.root/path).read_bytes()+b'tamper')
        self.assertEqual(self.vault.search_sources('needle', tags=['lamb']), [])
        self.assertEqual(self.vault.recall_context('needle', tags=['lamb'], include_semantic=False)['attributed_context'], [])


    def test_filtered_capture_types_require_explicit_original_type(self):
        self.setup_taxonomy()
        decision = self.record('Lamb oven needle decision.', page_type='decision')
        self.run_job()
        missing = self.record('Lamb oven needle missing page type.')
        self.run_job()
        for tags in ([], ['lamb']):
            for kind, expected in [('decision', [decision]), ('source', [])]:
                with self.subTest(tags=tags, page_type=kind):
                    result = self.vault.recall_context(
                        'needle', tags=tags, page_types=[kind], include_semantic=False)
                    self.assertEqual([row['path'] for row in result['attributed_context']], expected)
        unfiltered = self.vault.recall_context('needle', include_semantic=False)
        self.assertEqual({row['path'] for row in unfiltered['attributed_context']}, {decision, missing})

    def test_registered_match_survives_more_than_one_hundred_nonmatches(self):
        import json
        import sqlite3
        from second_brain_mcp.attributed_capture_store import DB_REL
        from second_brain_mcp.attributed_capture_recall import attributed_capture_context
        self.setup_taxonomy()
        path = self.record('Lamb oven needle retained original.')
        self.run_job()
        with sqlite3.connect(self.root/DB_REL) as db:
            template = db.execute('SELECT * FROM capture_taxonomy WHERE path=?', (path,)).fetchone()
            columns = [r[1] for r in db.execute('PRAGMA table_info(capture_taxonomy)')]
            for i in range(105):
                fake = f'raw/sources/aaa{i:03}.md'
                db.execute('INSERT INTO records VALUES (?,?,?,?,?)', (fake, 'a'*64, 'b'*64, 'needle '*50, 1.))
                db.execute('INSERT INTO originals_fts VALUES (?,?)', (fake, 'needle '*50))
                row = list(template);row[0:3] = [fake, 'a'*64, 'b'*64]
                row[columns.index('metadata')] = json.dumps({'categories':['technology'], 'tags':['beef']})
                db.execute('INSERT INTO capture_taxonomy VALUES ('+','.join('?' for _ in row)+')', row)
        reports, _ = attributed_capture_context(self.root, 'needle', tags=['lamb'])
        self.assertEqual([r['path'] for r in reports], [path])


class SemanticFilterTests(unittest.TestCase):
    def test_match_below_semantic_caps_and_cache_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); (root/'wiki').mkdir()
            for i in range(56):
                labels='["lamb"]' if i==55 else '["beef"]'
                (root/f'wiki/{i:02}.md').write_text(f'---\ntitle: needle\ntype: concept\ncategories_json: ["recipes"]\ntags_json: {labels}\n---\nneedle supporting information.')
            vault=Vault(root, openai_enabled=True, openai_client=FakeOpenAIClient(), embedding_model='fixture', embedding_dimensions=3)
            vault.reindex_embeddings()
            self.assertEqual([i['path'] for i in vault.semantic_search_wiki('needle', tags=['lamb'])], ['wiki/55.md'])
            self.assertEqual([i['path'] for i in vault._semantic_results_for_embedding([1.,0.,0.],10, query='needle', tags=['lamb'])], ['wiki/55.md'])
            balanced=vault.recall_context('needle', tags=['lamb'], mode='balanced', include_recent=False)
            fast=vault.recall_context('needle', tags=['баранина'], mode='fast', include_recent=False)
            different=vault.recall_context('needle', tags=['beef'], mode='fast', include_recent=False)
            self.assertEqual(fast['cache_status'], 'hit')
            self.assertEqual(different['cache_status'], 'miss')
            self.assertTrue(all(i['path']=='wiki/55.md' for i in balanced['recommended_context']))


class NativeFilterTests(unittest.IsolatedAsyncioTestCase):
    async def test_schema_and_actual_native_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'wiki').mkdir()
            for name, tag in (('match','lamb'),('other','beef')):
                (root/f'wiki/{name}.md').write_text(f'---\ntitle: needle {name}\ntype: concept\ncategories_json: ["recipes"]\ntags_json: ["{tag}"]\n---\nneedle evidence.')
            vault=Vault(root,openai_enabled=True,openai_client=FakeOpenAIClient(),embedding_model='fixture',embedding_dimensions=3)
            vault.reindex_embeddings()
            async with Client(create_sdk_server(vault), mode='legacy') as client:
                schemas={t.name:t.input_schema for t in (await client.list_tools()).tools}
                for name in FILTER_TOOLS:
                    self.assertTrue({'category','tags','tag_match'} <= schemas[name]['properties'].keys())
                    result=await client.call_tool(name, {'query':'needle', 'category':'Рецепты', 'tags':['баранина']})
                    self.assertFalse(result.is_error, (name,result.content))
                    self.assertNotIn('wiki/other.md', str(result.structured_content))
                invalid=await client.call_tool('search_wiki', {'query':'needle','tags':['unknown']})
                self.assertTrue(invalid.is_error)
