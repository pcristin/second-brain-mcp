import unittest
from second_brain_mcp.memory_taxonomy import tag_candidates


class SpecificCandidateTests(unittest.TestCase):
    def test_generic_occurrences_contained_in_specific_phrases_do_not_consume_questions(self):
        tags=tag_candidates('Smart contract security','Smart contract security analysis.',{})
        self.assertIn('smart-contract-security',tags)
        self.assertNotIn('security',tags)
        tags=tag_candidates('Code review','Code review.',{})
        self.assertIn('code-review',tags)
        self.assertNotIn('review',tags)

    def test_independent_generic_occurrence_retains_generic_tag(self):
        tags=tag_candidates('Smart contract security','Smart contract security and security.',{})
        self.assertIn('smart-contract-security',tags);self.assertIn('security',tags)
