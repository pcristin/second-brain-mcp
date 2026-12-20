"""Bounded whole-counterevidence batch planning for individual claims."""
from .project_catalog import canonical_json
from .read_verification import (questions_for, MAX_SOURCES, MAX_REQUEST_BYTES,
                                POLICY as READ_POLICY)


def _fits(documents, claim, query, as_of, model):
    state = {'policy_version': READ_POLICY, 'query': query.strip(),
             'requested_as_of': as_of, 'sources': documents, 'claims': [claim]}
    return len(canonical_json({'state': state, 'questions': questions_for(documents, [claim]),
                               'model': model}).encode()) <= MAX_REQUEST_BYTES


def plan_claim_batches(documents, claim, query, as_of, model, index):
    by_path = {doc['path']: doc for doc in documents}
    positive = claim['citation_paths']
    if any(path not in by_path for path in positive):
        return [], 'claim_source_excluded'
    base = [by_path[path] for path in positive]
    if not _fits(base, claim, query, as_of, model):
        return [], 'claim_context_too_large'
    tasks, batch = [], list(base)
    for doc in documents:
        if doc['path'] in positive:
            continue
        if len(batch) >= MAX_SOURCES or not _fits([*batch, doc], claim, query, as_of, model):
            if len(batch) == len(base):
                return [], 'counterevidence_request_too_large'
            tasks.append({'claim': index, 'paths': [d['path'] for d in batch], 'result': None})
            batch = list(base)
        if len(batch) >= MAX_SOURCES or not _fits([*batch, doc], claim, query, as_of, model):
            return [], 'counterevidence_request_too_large'
        batch.append(doc)
    tasks.append({'claim': index, 'paths': [d['path'] for d in batch], 'result': None})
    return tasks, ''


def plan_batches(documents, claims, query, as_of, model):
    tasks, errors = [], {}
    for index, claim in enumerate(claims):
        batches, reason = plan_claim_batches(documents, claim, query, as_of, model, index)
        tasks.extend(batches)
        if reason:
            errors[str(index)] = reason
    return tasks, errors
