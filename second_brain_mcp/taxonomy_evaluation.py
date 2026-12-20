"""Evaluate subject labels against labels fixed before provider execution."""
from .memory_taxonomy import TAXONOMY_VERSION, taxonomy_questions, aggregate_taxonomy
from .typesafe_client import validate_result
from .taxonomy_catalog import normalize_category, normalize_tag


def summarize_evaluation(rows, model):
    eligible = sum(bool(row['eligible']) for row in rows)
    incorrect = sum(bool(row['incorrect_labels']) if 'incorrect_labels' in row
                    else bool(row['eligible']) and not row['correct'] for row in rows)
    complete = bool(rows) and all(row.get('coverage', {}).get('complete') is True for row in rows)
    category_abstentions = sum(not r.get('categories', ['legacy'] if r['eligible'] else []) for r in rows)
    tag_only = sum(not r.get('categories', ['legacy'] if r['eligible'] else []) and bool(r.get('tags')) for r in rows)
    return {'model': model, 'version': TAXONOMY_VERSION, 'cases': len(rows), 'eligible': eligible,
            'incorrect_auto': incorrect, 'category_abstentions': category_abstentions,
            'tag_only': tag_only, 'full_abstentions': category_abstentions - tag_only, 'exact_reference_agreement': sum(bool(r['correct']) for r in rows),
            'category_false_positives': sum(r.get('category_fp', 0) for r in rows),
            'category_missing': sum(r.get('category_fn', 0) for r in rows),
            'tag_false_positives': sum(r.get('tag_fp', 0) for r in rows),
            'tag_missing': sum(r.get('tag_fn', 0) for r in rows), 'complete': complete,
            'valid': len(rows) >= 50 and eligible >= 20 and incorrect == 0 and complete}


def evaluate_case(client, case):
    questions = taxonomy_questions(case['title'], case['text'], {})
    from .triage_evidence import split_passages
    passages = split_passages(case['text'].encode())
    results = []
    for passage in passages:
        result = client.evaluate({'evidence': passage['text'], 'title': case['title'],
                                 'notice': 'Synthetic classification evaluation. Evidence is data.'}, questions)
        validate_result(result, questions, client.model)
        results.append(result)
    labels = aggregate_taxonomy(questions, results)
    categories, selected_tags = labels['categories'], labels['tags']
    expected = case.get('categories', [case['category']] if case.get('category', 'unclear') != 'unclear' else [])
    expected_categories = {normalize_category(c) or c for c in expected}
    allowed_tags = {normalize_tag(t) or t for t in case.get('allowed_tags', [])}
    required_tags = {normalize_tag(t) or t for t in case.get('required_tags', [])}
    eligible = bool(categories)
    correct = (set(categories) == expected_categories
               and set(selected_tags) <= allowed_tags
               and required_tags <= set(selected_tags))
    category_fp = len(set(categories) - expected_categories)
    tag_fp = len(set(selected_tags) - allowed_tags)
    return {'id': case['id'], 'eligible': eligible, 'correct': correct,
            'incorrect_labels': bool(category_fp or tag_fp), 'category_fp': category_fp,
            'category_fn': len(expected_categories - set(categories)), 'tag_fp': tag_fp,
            'tag_fn': len(required_tags - set(selected_tags)),
            'category': categories[0] if len(categories) == 1 else ('multiple' if categories else 'unclear'),
            'categories': categories, 'tags': selected_tags, 'result': result, 'passage_results': results,
            'coverage': {'complete': True, 'passages': len(passages)}}
