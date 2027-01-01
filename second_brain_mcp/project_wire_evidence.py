"""Compact large requests without altering source text or local source proofs."""
from collections import Counter
import json
import re

from .project_catalog import canonical_json, sha256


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
    return canonical_json({k: metadata[k] for k in _SHARED if k in metadata})


def compact_state(state, original_request):
    """Keep local receipts in the cache identity, never as positive support."""
    documents = state['sources']
    profiles = [_profile(doc['metadata']) for doc in documents]
    counts = Counter(profiles)
    refs, sources = {}, []
    for document, profile in zip(documents, profiles, strict=True):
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
        if profile != '{}' and counts[profile] > 1:
            source['metadata_ref'] = refs.setdefault(profile, len(refs))
            for key in _SHARED:
                metadata.pop(key, None)
        sources.append(source)
    return {**state, 'sources': sources, 'shared_metadata': [json.loads(key) for key in refs],
            'unpacked_request_sha256': sha256(original_request)}
