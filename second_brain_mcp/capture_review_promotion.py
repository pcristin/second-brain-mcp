"""Validate original-bound review provenance before an explicit promotion.

This authenticates the stored binding, not the truth of the captured claims.
Generic historical reviews retain their existing promotion contract.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from uuid import UUID

from .capture_evidence import CONTEXT_FIELDS, _page, payload
from .capture_service import _validate_request
from .frontmatter import yaml_scalar
from .memory_capture import CaptureRequest
from .reviews import review_items, review_project
from .source_connections import parse_raw_source


_MARKERS = ('captured input review', 'original input and intent:',
            'exact source sha256:', 'capture payload sha256:')
_PRIVACY = {'public': 0, 'personal': 1, 'sensitive': 2}


def capture_promotion_provenance(root: Path, block: str, *, content: str,
                                 privacy: str) -> dict | None:
    """Return checked provenance or fail closed for any capture binding marker."""
    if not any(marker in block.casefold() for marker in _MARKERS):
        return None
    if not isinstance(content, str) or not content.strip():
        raise ValueError('explicit approved content is required to promote a captured input')
    return _checked_provenance(root, block, privacy)


def capture_review_project(root, block):
    """Older requests have the parent only in the hash-bound original."""
    return _checked_provenance(root, block, "sensitive").get("approved_project_id", "")


def _checked_provenance(root, block, privacy):
    try:
        return _bound_provenance(root, block, privacy)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        raise ValueError('capture review binding is invalid or privacy would be downgraded') from exc


def _bound_provenance(root, block, privacy):
    items = review_items(block, default_status='unresolved')
    if len(items) != 1:
        raise ValueError('ambiguous review')
    item = items[0]
    fields = {}
    for name in ('Review obligation', 'Original input and intent', 'Exact source SHA256',
                 'Capture payload SHA256'):
        matches = re.findall(r'^' + re.escape(name) + r': ([^\n]+)$', item['context'], re.MULTILINE)
        if len(matches) != 1:
            raise ValueError('missing or duplicate binding field')
        fields[name] = matches[0]
    digest = fields['Capture payload SHA256']
    file_hash = fields['Exact source SHA256']
    path = fields['Original input and intent']
    if (not re.fullmatch('[a-f0-9]{64}', digest)
            or not re.fullmatch('[a-f0-9]{64}', file_hash)
            or item['title'] != 'Captured input review ' + digest
            or not re.fullmatch(r'raw/(sources|inbox)/capture-' + digest + r'\.md', path)):
        raise ValueError('invalid identity')
    root = Path(root).resolve()
    target = root/path
    if (any(p.is_symlink() for p in (target, target.parent, target.parent.parent))
            or not target.resolve().is_relative_to(root)
            or not target.is_file() or target.stat().st_size > 1000000):
        raise ValueError('unsafe source path')
    raw = target.read_bytes()
    if hashlib.sha256(raw).hexdigest() != file_hash:
        raise ValueError('source changed')
    document = parse_raw_source(path, path, raw)
    if document is None or document.content_sha256 != digest:
        raise ValueError('payload changed')
    value = json.loads(document.content)
    if not isinstance(value, dict) or set(value) != {'schema', 'input', 'caller_context', 'provenance', 'interpretation'}:
        raise ValueError('invalid payload schema')
    context, original, refs = value['caller_context'], value['input'], value['provenance']
    if not isinstance(context, dict):
        raise ValueError('invalid capture context')
    marker = review_project(block)
    project_id = context.get('approved_project_id', '')
    expected_fields = set(CONTEXT_FIELDS) | {'purpose'}
    if project_id:
        if not isinstance(project_id, str) or str(UUID(project_id)) != project_id:
            raise ValueError('invalid capture project')
        expected_fields.add('approved_project_id')
    if (set(context) != expected_fields or (marker and marker != project_id)
            or not isinstance(original, dict) or set(original) != {'content', 'intent'}
            or not isinstance(refs, dict) or set(refs) != {'paths', 'uris'}
            or any(not isinstance(v, list) or any(not isinstance(s, str) for s in v) for v in refs.values())
            or any(not isinstance(v, str) for k, v in context.items() if k not in {'page_type', 'status'})
            or any(context[k] is not None and not isinstance(context[k], str) for k in ('page_type', 'status'))):
        raise ValueError('invalid payload structure')
    request, references = _validate_request(CaptureRequest(**context, **original,
        source_paths=refs['paths'], source_uris=refs['uris']))
    if payload(request, references) != document.content:
        raise ValueError('noncanonical payload')
    expected = _page(request, document.content, digest, document.metadata['first_retained_at'], yaml_scalar)
    if expected.encode() != raw:
        raise ValueError('invalid source projection')
    expected_path = f"raw/{'inbox' if request.privacy == 'sensitive' else 'sources'}/capture-{digest}.md"
    kind = 'requested_review' if request.purpose == 'request_review' else 'policy_review'
    expected_context = (
        f'Review obligation: {kind}\nOriginal input and intent: {path}\n'
        f'Exact source SHA256: {file_hash}\nCapture payload SHA256: {digest}\n'
        'Recording is complete; the requested review is not performed by capture. '
        'Read the full original and intent before deciding. No factual claim is verified.')
    if path != expected_path or item['context'] != expected_context:
        raise ValueError('review context changed')
    privacy_fields = re.findall(r'^- Privacy: (\S+)$', block, re.MULTILINE)
    if len(privacy_fields) != 1 or privacy_fields[0] != request.privacy:
        raise ValueError('review privacy changed')
    if privacy not in _PRIVACY or _PRIVACY[privacy] < _PRIVACY[request.privacy]:
        raise ValueError('privacy downgrade')
    return {**context, 'sources': list(dict.fromkeys([path, *references.paths, *references.uris])),
            'source_uri': references.uris[0] if references.uris else '',
            'trust_zone': request.trust_zone.casefold() or 'untrusted'}
