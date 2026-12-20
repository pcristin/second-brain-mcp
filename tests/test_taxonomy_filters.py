import unittest
from second_brain_mcp.taxonomy_filters import TaxonomyFilter


class TaxonomyFilterTests(unittest.TestCase):
    def test_aliases_and_matching(self):
        selected = TaxonomyFilter.parse(category='Рецепты', tags=['баранина', 'lamb'], tag_match='and')
        self.assertEqual(selected.tags, ('lamb',))
        self.assertTrue(selected.matches({'categories': ['recipes'], 'tags': ['lamb']}))
        self.assertFalse(selected.matches({'categories': ['technology'], 'tags': ['lamb']}))

    def test_modes_and_defaults(self):
        self.assertFalse(TaxonomyFilter.parse(tags=[]).active)
        both = TaxonomyFilter.parse(tags=['lamb', 'beef'])
        either = TaxonomyFilter.parse(tags=['lamb', 'beef'], tag_match='or')
        self.assertFalse(both.matches({'tags': ['lamb']}))
        self.assertTrue(either.matches({'tags': ['lamb']}))
        self.assertEqual(either.identity, TaxonomyFilter.parse(tags=['beef', 'lamb'], tag_match='or').identity)

    def test_fail_closed(self):
        for arguments in ({'category': ''}, {'category': 1}, {'category': 'unknown'},
                          {'tags': 'lamb'}, {'tags': [1]}, {'tags': ['unknown']},
                          {'tags': ['lamb']*17}, {'tag_match': 'AND'}, {'tag_match': None}):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                TaxonomyFilter.parse(**arguments)
