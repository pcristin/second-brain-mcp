"""Compact large requests without altering source text or local source proofs."""
from collections import Counter
import hashlib
import json
import re

from .project_catalog import canonical_json


# The first representation shares only trust and classification fields.
_SHARED = ('privacy', 'review_required', 'trust_zone', 'retention',
           'taxonomy_version', 'triage_category')
_ATTRIBUTES = ('type', 'scope', 'status', 'speaker', 'speaker_role',
               'confidence', 'sources', 'categories_json')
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


def _attributes(metadata):
    return tuple((k, metadata[k]) for k in _ATTRIBUTES if k in metadata)


def _self_links(source):
    # Only index small, generated self-links. Other citations stay verbatim.
    items = source.get('project_memberships', [])
    if (items and len(items) <= 16 and all(
            item.get('cites_self') and len(item['project_id']) <= 128 for item in items)):
        return [item['project_id'] for item in items]
    return []


def _heading(title, text):
    return bool(title and '\n' not in title and text.lstrip().startswith('# ' + title + '\n'))


def evidence_budget(limit):
    """Count only unavoidable bytes before choosing the final representation."""
    shared, attributes, projects = {}, {}, set()

    def admit(document):
        nonlocal limit
        source = _source(document)
        meta = source['metadata']
        for values, seen in ((_profile(meta), shared), (_attributes(meta), attributes)):
            if not values:
                continue
            if values not in seen:
                seen[values] = dict(values)
                limit -= len(canonical_json(seen[values]).encode())
            else:
                # Reuse large identical strings without changing the original digest.
                document['metadata'].update(seen[values])
            for key, _ in values:
                del meta[key]
        if _heading(meta.get('title'), source['text']):
            del meta['title']
        if meta.get('updated') and meta['updated'] == meta.get('created'):
            del meta['updated']
        if links := _self_links(source):
            del source['project_memberships']
            for project in links:
                if project not in projects:
                    projects.add(project)
                    limit -= len(canonical_json(project).encode())
        # Table columns replace field names. Count values for those columns,
        # other metadata and the complete body. Final sizing includes escapes.
        values = [meta.pop(k) for k in ('title', 'created', 'updated', 'observed_at') if k in meta]
        limit -= len(canonical_json([*source.values(), *values]).encode())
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


def table_state(compact):
    """A single self-describing JSON text keeps table whitespace predictable."""
    columns = [
        'path', 'shared_metadata index (zero-based)', 'attributes index (zero-based)',
        'title (true = first # heading)', 'created', 'updated (true = created)',
        'observed_at', 'self-cited project indexes in projects (zero-based)',
        'remaining metadata', 'remaining source fields', 'text',
    ]
    attributes, projects, rows = {}, {}, []
    for document in compact['sources']:
        extra = document.copy()
        path, text = extra.pop('path'), extra.pop('text')
        ref = extra.pop('metadata_ref', None)
        meta = extra.pop('metadata').copy()
        profile = _attributes(meta)
        attrs = attributes.setdefault(profile, len(attributes))
        for key, _ in profile:
            del meta[key]
        title = meta.pop('title', None)
        if _heading(title, text):
            title = True
        created = meta.pop('created', None)
        updated = meta.pop('updated', None)
        if updated and updated == created:
            updated = True
        links = None
        if ids := _self_links(extra):
            del extra['project_memberships']
            links = [projects.setdefault(p, len(projects)) for p in ids]
        rows.append([path, ref, attrs, title, created, updated, meta.pop('observed_at', None),
                     links, meta, extra, text])
    return canonical_json({**compact, 'source_columns': columns, 'projects': list(projects),
                          'attributes': [dict(key) for key in attributes], 'sources': rows})
