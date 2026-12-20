"""Consumer-facing discovery, normalization, completeness and input boundaries."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from second_brain_mcp.taxonomy_catalog import catalog_snapshot
from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault


class CatalogDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.vault = Vault(Path(self.directory.name), write_enabled=False, openai_enabled=False)
        self.executor = ToolExecutor(self.vault)

    def catalog(self, **arguments):
        self.assertIn('get_memory_catalog', list(self.executor.tool_registry))
        result = self.executor.execute('get_memory_catalog', arguments)
        self.assertFalse(result.is_error, result.content)
        return result.structured_content

    def test_default_discovery_exposes_definitions_and_bounded_tags(self):
        result = self.catalog()
        self.assertEqual({v['id'] for v in result['categories']}, {
            'recipes', 'technology', 'travel', 'food', 'health', 'finance',
            'work', 'learning', 'entertainment', 'home', 'personal', 'ideas'})
        for entry in result['categories'] + result['tags']:
            for key in ('name_en', 'name_ru', 'definition', 'facet', 'categories'):
                self.assertTrue(entry[key], (entry['id'], key))
            self.assertIsInstance(entry['aliases'], list)
        self.assertEqual(len(result['tags']), 25)
        self.assertEqual(result['next_offset'], 25)
        self.assertEqual(result['offset'], 0)
        self.assertIsNone(result['category'])
        self.assertRegex(result['catalog_sha256'], r'^[0-9a-f]{64}$')
        self.assertTrue(result['catalog_version'].startswith('subject-v2-'))

    def test_paging_exposes_every_approved_tag_once_in_canonical_order(self):
        expected = sorted(v['id'] for v in catalog_snapshot()['tags'])
        offset, actual = 0, []
        while offset is not None:
            page = self.catalog(limit=17, offset=offset)
            self.assertEqual(page['total_tags'], len(expected))
            actual.extend(v['id'] for v in page['tags'])
            offset = page['next_offset']
        self.assertEqual(actual, expected)
        self.assertEqual(len(set(actual)), len(actual))
        beyond = self.catalog(offset=len(expected) + 1)
        self.assertEqual(beyond['tags'], [])
        self.assertIsNone(beyond['next_offset'])

    def test_bilingual_alias_mentions_return_only_known_requested_tags(self):
        for query in ('cool recipes with lamb in the oven', 'крутые рецепты: баранина и духовка'):
            with self.subTest(query=query):
                result = self.catalog(category='Рецепты', query=query)
                self.assertEqual(result['category'], 'recipes')
                self.assertEqual([v['id'] for v in result['tags']], ['lamb', 'oven'])
                self.assertEqual(len(result['categories']), 12)

    def test_unknown_adjective_is_not_an_approved_tag(self):
        result = self.catalog(query='cool')
        self.assertEqual(result['tags'], [])
        self.assertEqual(result['total_tags'], 0)
        self.assertIsNone(result['next_offset'])
        self.assertIn('recipes', [v['id'] for v in result['categories']])

    def test_category_association_narrows_listing_and_query(self):
        result = self.catalog(category='recipes', limit=100)
        self.assertIn('lamb', [v['id'] for v in result['tags']])
        self.assertNotIn('python', [v['id'] for v in result['tags']])
        self.assertTrue(all('recipes' in v['categories'] for v in result['tags']))
        self.assertEqual(self.catalog(category='recipes', query='python')['tags'], [])
        self.assertEqual([v['id'] for v in self.catalog(query='python')['tags']], ['python'])

    def test_responses_are_detached_from_catalog_state(self):
        original = self.catalog(category='recipes')
        original['categories'][0]['aliases'].append('invented-category')
        original['tags'][0]['id'] = 'invented-tag'
        after = self.catalog(category='recipes')
        self.assertNotIn('invented-category', after['categories'][0]['aliases'])
        self.assertNotIn('invented-tag', [v['id'] for v in after['tags']])

    def test_invalid_constraints_fail_instead_of_broadening(self):
        for arguments in (
            {'category': 'unknown-category'}, {'category': ''}, {'category': False},
            {'query': None}, {'query': ['lamb']}, {'query': 'x' * 2001},
            {'limit': 0}, {'limit': 101}, {'limit': True}, {'limit': 1.5},
            {'offset': -1}, {'offset': True}, {'offset': None}, {'offset': 1.5},
        ):
            with self.subTest(arguments=arguments):
                self.assertIn('get_memory_catalog', list(self.executor.tool_registry))
                result = self.executor.execute('get_memory_catalog', arguments)
                self.assertTrue(result.is_error)
                self.assertIsNone(result.structured_content)
                self.assertNotIn('internal tool error', str(result.content))

    def test_core_profile_exposes_read_only_tool_without_provider_or_writes(self):
        with patch.dict(os.environ, {'SECOND_BRAIN_TOOL_PROFILE': 'core'}):
            executor = ToolExecutor(self.vault)
        self.assertIn('get_memory_catalog', executor.tool_registry)
        annotation = executor.tool_schemas['get_memory_catalog']['annotations']
        self.assertTrue(annotation['readOnlyHint'])
        self.assertTrue(annotation['idempotentHint'])
        self.assertFalse(annotation['destructiveHint'])
        self.assertFalse(annotation['openWorldHint'])
        result = executor.execute('get_memory_catalog', {'query': 'yoghurt'})
        self.assertFalse(result.is_error, result.content)
        self.assertEqual([v['id'] for v in result.structured_content['tags']], ['yogurt'])
