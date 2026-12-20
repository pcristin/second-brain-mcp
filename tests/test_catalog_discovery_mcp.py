"""A discovery-to-filtered-recall journey through the actual MCP SDK."""
from pathlib import Path
import tempfile
import unittest

from mcp import Client
from second_brain_mcp.mcp_adapter import create_sdk_server
from second_brain_mcp.vault import Vault


class CatalogDiscoveryMcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_discover_labels_then_retrieve_recipe_without_invented_tags(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'wiki').mkdir()
            for name, category, tags in (
                ('dish', 'recipes', '["lamb", "oven"]'),
                ('search', 'technology', '["python"]'),
            ):
                (root/f'wiki/{name}.md').write_text(
                    f'---\ntitle: cool recipes {name}\ntype: concept\n'
                    f'categories_json: ["{category}"]\ntags_json: {tags}\n---\n'
                    'cool recipes needle evidence.', encoding='utf-8')
            vault = Vault(root, write_enabled=False, openai_enabled=False)
            async with Client(create_sdk_server(vault), mode='legacy') as client:
                self.assertIn('get_memory_catalog', client.instructions)
                tools = {t.name: t for t in (await client.list_tools()).tools}
                self.assertIn('get_memory_catalog', tools)
                self.assertTrue(tools['get_memory_catalog'].annotations.read_only_hint)
                catalog = await client.call_tool('get_memory_catalog', {'query': 'cool'})
                self.assertFalse(catalog.is_error)
                self.assertEqual(catalog.structured_content['tags'], [])
                categories = {v['id']: v for v in catalog.structured_content['categories']}
                self.assertIn('recipes', categories)
                result = await client.call_tool('recall_context', {
                    'query': 'show me cool recipes', 'category': categories['recipes']['id'],
                    'include_recent': False,
                })
                self.assertFalse(result.is_error, result.content)
                self.assertEqual([v['path'] for v in result.structured_content['recommended_context']],
                                 ['wiki/dish.md'])
                tags = await client.call_tool('get_memory_catalog', {
                    'category': 'Рецепты', 'query': 'баранина в духовке'})
                self.assertEqual([v['id'] for v in tags.structured_content['tags']], ['lamb', 'oven'])
                result = await client.call_tool('search_wiki', {
                    'query': 'needle', 'category': 'recipes',
                    'tags': [v['id'] for v in tags.structured_content['tags']],
                })
                self.assertFalse(result.is_error)
                self.assertEqual([v['path'] for v in result.structured_content['items']], ['wiki/dish.md'])
