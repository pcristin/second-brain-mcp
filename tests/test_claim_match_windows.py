"""Compare the bounded claim search with Python's full regular-expression scan."""
import random
import unittest
from unittest.mock import patch

from second_brain_mcp import claim_extraction as claims


class ClaimWindowTests(unittest.TestCase):
    def test_sparse_relation_words_bound_the_searched_text(self):
        filler = 'unrelated navigation entry. ' * 3000
        body = filler + 'The user prefers Alpha.\n' + filler
        original = claims.SIMPLE_CLAIM_RE
        spans = []
        class MeasuredRegex:
            def finditer(self, haystack, start=0, end=None):
                stop = len(haystack) if end is None else end
                spans.append(stop - start)
                return original.finditer(haystack, start, stop)
        with patch.object(claims, 'SIMPLE_CLAIM_RE', MeasuredRegex()):
            found = claims.extract_page_claims('wiki/a.md', body)
        self.assertEqual([c.value for c in found], ['Alpha'])
        self.assertLess(sum(spans), 1024)

    def test_bounded_matches_equal_original_on_whitespace_and_overlaps(self):
        rng = random.Random(9032)
        choices = ('the user', 'Other', 'Works on', ' iS', 'depends on', ' avoids',
                   ' ', '  ', '\n', '\n' * 200, 'Z' * 81, 'A' * 180,
                   ' item.', ' false signal.', 'ß', ' ſhelf', '\u2028', '!')
        for _ in range(75):
            text = ''.join(rng.choices(choices, k=110)) + '\nThe user prefers Alpha.'
            expected = [(m.span(), m.groups()) for m in claims.SIMPLE_CLAIM_RE.finditer(text)]
            matches = claims.simple_claim_matches(text)
            self.assertEqual([(m.span(), m.groups()) for m in matches], expected)
