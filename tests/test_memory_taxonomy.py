import json
import unittest


class TaxonomyTests(unittest.TestCase):
    def test_metadata_normalizes_aliases_and_rejects_malformed_values(self):
        from second_brain_mcp.memory_taxonomy import taxonomy_metadata
        self.assertEqual(taxonomy_metadata({'categories_json': '["Рецепты", "recipes"]',
                                          'tags_json': '["Баранина", "kebab", "kebab"]'}),
                         {'categories': ['recipes'], 'tags': ['kebab', 'lamb']})
        for value in ('not-json', '{}', '"recipes"', '[12, null]', '["../../private"]'):
            self.assertEqual(taxonomy_metadata({'categories_json': value})['categories'], [])

    def test_recipe_candidates_are_canonical_bounded_and_grounded(self):
        from second_brain_mcp.memory_taxonomy import tag_candidates
        tags = tag_candidates('Домашние кебабы', 'Фарш баранины, йогурт, лаваш. Запекать в духовке.', {})
        self.assertIn('kebab', tags)
        self.assertIn('lamb', tags)
        self.assertNotIn('vegetarian', tags)
        self.assertLessEqual(len(tags), 8)

    def test_search_aliases_are_cross_language_and_do_not_change_body(self):
        from second_brain_mcp.memory_taxonomy import taxonomy_search_text, taxonomy_match
        metadata = {'categories_json': '["recipes"]', 'tags_json': '["lamb", "kebab"]'}
        self.assertIn('рецепты', taxonomy_search_text(metadata))
        for query in ('cool recipes', 'cool recipies', 'интересные рецепты', 'lamb dishes'):
            self.assertGreater(taxonomy_match(query, metadata), 0)
        self.assertEqual(taxonomy_match('SQLite migration', metadata), 0)

    def test_unbounded_or_unsafe_tag_values_are_rejected(self):
        from second_brain_mcp.memory_taxonomy import taxonomy_metadata
        data = taxonomy_metadata({'tags_json': json.dumps(['x' * 100, '../private', 'oven', 'a\nb'])})
        self.assertEqual(data['tags'], ['oven'])

    def test_frontmatter_and_generic_query_modifiers_do_not_become_tags(self):
        from second_brain_mcp.memory_taxonomy import tag_candidates, taxonomy_query_terms
        self.assertEqual(tag_candidates('First record', '---\ntitle: First record\nprivacy: personal\ntype: decision\n---\nUse SQLite for storage.', {}), ['sqlite'])
        self.assertNotIn('cool', taxonomy_query_terms('cool recipes'))
        self.assertNotIn('крутые', taxonomy_query_terms('крутые рецепты'))
