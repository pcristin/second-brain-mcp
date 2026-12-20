"""Positive subjects survive other passages; incomplete evidence never applies."""
import unittest
from second_brain_mcp.memory_taxonomy import taxonomy_questions, aggregate_taxonomy


def response(questions, positive):
    answers = {}
    for qid in questions:
        choice = 'yes' if qid in positive else 'no'
        answers[qid] = {'type': 'choice', 'choice': choice, 'confidence': .9,
                        'probabilities': {c: .9 if c == choice else .05 for c in ('yes', 'no', 'unclear')}}
    return {'answers': answers}


class IndependentEvidenceTests(unittest.TestCase):
    def test_cross_category_evidence_in_different_passages_is_retained(self):
        q = taxonomy_questions('', 'Due diligence analyst QA', {})
        labels = aggregate_taxonomy(q, [response(q, {'category_finance'}), response(q, {'category_work'})])
        self.assertEqual(labels['categories'], ['finance', 'work'])

    def test_missing_passage_question_fails_closed_even_with_positive_elsewhere(self):
        q = taxonomy_questions('', 'Due diligence', {})
        missing = response(q, set()); del missing['answers']['category_finance']
        self.assertEqual(aggregate_taxonomy(q, [response(q, {'category_finance'}), missing]),
                         {'categories': [], 'tags': []})

    def test_injected_unknown_and_mismatched_subject_ids_cannot_be_selected(self):
        q = taxonomy_questions('', 'Lamb', {})
        q['tag_0']['instructions']['tag'] = 'private-company'
        q['category_finance']['instructions']['category'] = 'work'
        labels = aggregate_taxonomy(q, [response(q, {'category_finance', 'tag_0'})])
        self.assertEqual(labels, {'categories': [], 'tags': []})

    def test_all_categories_preserved_and_tags_do_not_need_a_single_primary_subject(self):
        q = taxonomy_questions('', 'Lamb', {})
        labels = aggregate_taxonomy(q, [response(q, set(q))])
        self.assertEqual(len(labels['categories']), 11)
        self.assertNotIn('ideas', labels['categories'])
        self.assertEqual(labels['tags'], ['lamb'])

    def test_registered_id_cannot_be_substituted_into_another_question_binding(self):
        q = taxonomy_questions('', 'Lamb', {})
        q['tag_0']['instructions']['tag'] = 'beef'
        self.assertEqual(aggregate_taxonomy(q, [response(q, {'tag_0'})])['tags'], [])

    def test_missing_confidence_and_nonfinite_probability_fail_closed(self):
        q = taxonomy_questions('', 'Lamb', {})
        for corruption in ('missing', 'nan'):
            value = response(q, {'category_recipes'})
            if corruption == 'missing': del value['answers']['category_recipes']['confidence']
            else: value['answers']['category_recipes']['probabilities']['yes'] = float('nan')
            self.assertEqual(aggregate_taxonomy(q, [value]), {'categories': [], 'tags': []})

    def test_ideas_is_fallback_and_survives_only_without_another_subject(self):
        q = taxonomy_questions('', 'Lamb', {})
        self.assertEqual(aggregate_taxonomy(q, [response(q, {'category_ideas', 'category_work'})])['categories'], ['work'])
        self.assertEqual(aggregate_taxonomy(q, [response(q, {'category_ideas'})])['categories'], ['ideas'])

    def test_provider_rounded_probability_contract_is_shared_by_both_aggregators(self):
        from second_brain_mcp.memory_taxonomy import aggregate_answer
        from second_brain_mcp.typesafe_client import validate_result
        q = taxonomy_questions('', 'Lamb', {})
        for mass_tail in (.04, .06):  # Hundredths-grid mass .99 and1.01.
            with self.subTest(mass_tail=mass_tail):
                result = response(q, {'category_recipes', 'tag_0'})
                result.update(model='jev-1.13.0', usage={'input_tokens': 1})
                for answer in result['answers'].values():
                    selected = answer['choice']
                    answer['probabilities'] = {c: .75 if c == selected else .2 if c != 'unclear' else mass_tail
                                               for c in ('yes', 'no', 'unclear')}
                validate_result(result, q, 'jev-1.13.0')
                wiki = aggregate_answer('category_recipes', [result['answers']['category_recipes']])
                self.assertEqual(wiki['choice'], 'yes')
                self.assertEqual(wiki['selected_probability'], .75)
                self.assertEqual(aggregate_taxonomy(q, [result]), {'categories': ['recipes'], 'tags': ['lamb']})
