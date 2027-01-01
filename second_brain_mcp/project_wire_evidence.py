"""Compact large requests without altering source text or local source proofs."""
from collections import Counter
import hashlib
import json
import re

from .project_catalog import canonical_json


# Keep scope, dates, status, authorship and user-defined fields inline.
_SHARED = ('privacy', 'review_required', 'trust_zone', 'retention',
           'taxonomy_version', 'triage_category')
_RECEIPTS = {'triage_decision_id': re.compile('[a-f0-9]{64}'),
             'triage_operation_id': re.compile('triage-[a-f0-9]{40}')}


def _memberships(raw, path):
    """Recognize only canonical, generated links. Preserve any other value verbatim."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        items = json.loads(raw)
        if not isinstance(items, list) or not items or canonical_json(items) != raw:
            return None
    except (ValueError, RecursionError):
        return None
    result = []
    for item in items:
        if (not isinstance(item, dict) or set(item) != {'project_id', 'citations', 'decision_id'}
                or not isinstance(item['project_id'], str) or not item['project_id']
                or not isinstance(item['decision_id'], str)
                or not _RECEIPTS['triage_decision_id'].fullmatch(item['decision_id'])
                or not isinstance(item['citations'], list) or not item['citations']
                or not all(isinstance(p, str) and p for p in item['citations'])):
            return None
        citations = ({'cites_self': True} if item['citations'] == [path]
                     else {'citations': item['citations']})
        result.append({'project_id': item['project_id'], **citations})
    return result


def _profile(metadata):
    # The flat front matter reader returns string keys and string values.
    return tuple((k, metadata[k]) for k in _SHARED if k in metadata)


def _source(document):
    metadata = dict(document['metadata'])
    source = {**document, 'metadata': metadata}
    source.pop('sha256', None)
    for key, pattern in _RECEIPTS.items():
        if isinstance(metadata.get(key), str) and pattern.fullmatch(metadata[key]):
            del metadata[key]
    memberships = _memberships(metadata.get('project_memberships_json'), document['path'])
    if memberships:
        del metadata['project_memberships_json']
        source['project_memberships'] = memberships
    return source


def evidence_budget(limit):
    """Count a lower bound, charging each shareable group just once."""
    seen = {}

    def admit(document):
        nonlocal limit
        source = _source(document)
        meta = source['metadata']
        profile = _profile(meta)
        if profile in seen:
            # Reuse the original strings for large identical front matter.
            # The digest and local verification still see every original value.
            document['metadata'].update(seen[profile])
            for key in _SHARED:
                meta.pop(key, None)
        else:
            seen[profile] = dict(profile)
        limit -= len(canonical_json(source).encode())
        return limit >= 0

    return admit


def measure(state, questions, model):
    """Hash canonical JSON incrementally, even for a large repeated header."""
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    digest = hashlib.sha256()
    size = 0
    for part in encoder.iterencode({'state': state, 'questions': questions, 'model': model}):
        encoded = part.encode()
        size += len(encoded)
        digest.update(encoded)
    return size, digest.hexdigest()


def compact_state(state, original_digest):
    """Keep local receipts in the cache identity, never as positive support."""
    documents = state['sources']
    profiles = [_profile(doc['metadata']) for doc in documents]
    counts = Counter(profiles)
    refs, sources = {}, []
    for document, profile in zip(documents, profiles, strict=True):
        source = _source(document)
        if profile and counts[profile] > 1:
            source['metadata_ref'] = refs.setdefault(profile, len(refs))
            for key in _SHARED:
                source['metadata'].pop(key, None)
        sources.append(source)
    return {**state, 'sources': sources, 'shared_metadata': [dict(key) for key in refs],
            'unpacked_request_sha256': original_digest}
