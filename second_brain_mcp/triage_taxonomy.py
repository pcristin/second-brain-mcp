"""Independent validation and reversible subject-label eligibility."""
from .memory_taxonomy import CATEGORY_CRITERIA, TAXONOMY_VERSION, taxonomy_binding, select_supported_categories
from .triage_evidence import owned_metadata_for


def taxonomy_actions(decision, bundle, validation, reasons):
    answers = decision.get('answers', {})
    expected = {'category_' + ident for ident in CATEGORY_CRITERIA}
    if not expected.intersection(answers):
        return []  # Legacy role-only decisions cannot authorize new subject metadata.
    from .triage_policy import _answer_ok, AUTO_METADATA_MIN
    blocked = [r for r in reasons if r != 'evaluation_unvalidated']
    profile = validation.get('taxonomy', {})
    if not (profile.get('valid') is True and profile.get('complete') is True and profile.get('model') == bundle['model']
            and profile.get('version') == TAXONOMY_VERSION and profile.get('cases', 0) >= 50
            and profile.get('eligible', 0) >= 20 and profile.get('incorrect_auto') == 0):
        blocked.append('taxonomy_evaluation_unvalidated')
    if not expected <= answers.keys() or not expected <= bundle['questions'].keys():
        blocked.append('invalid_taxonomy_question')
    categories, tags = [], []
    required = sorted(expected)
    for qid, answer in answers.items():
        category = qid.startswith('category_')
        if not category and not qid.startswith('tag_'): continue
        question = bundle['questions'].get(qid, {})
        ident = taxonomy_binding(qid, question)
        if ident is None:
            blocked.append('invalid_taxonomy_question'); continue
        if answer.get('choice') != 'yes' or not _answer_ok(answer, AUTO_METADATA_MIN): continue
        (categories if category else tags).append(ident)
        if not category: required.append(qid)
    categories = select_supported_categories(categories)
    if not categories: return []
    if bundle.get('manual_taxonomy_fields'): blocked.append('manual_taxonomy_metadata')
    return [{'action': 'taxonomy', 'categories': sorted(set(categories)), 'tags': sorted(set(tags)),
             'taxonomy_version': TAXONOMY_VERSION, 'required_questions': required,
             'eligible': not blocked, 'reasons': sorted(set(blocked))}]


def manual_taxonomy_fields(root, path, metadata):
    owned = owned_metadata_for(root, path)
    return [key for key in ('categories_json', 'tags_json', 'categories', 'tags')
            if key in metadata and (key not in owned or owned[key] != metadata[key])]
