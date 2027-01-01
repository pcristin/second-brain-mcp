"""Bounded, attributed records for inspection; never claims of current truth."""
from __future__ import annotations

import hashlib
import re

from .project_briefing_content import _frontmatter_lines, evidence_item
from .temporal_selection import parse_temporal_timestamp
from .triage_evidence import sensitive_text


MAX_OVERVIEW_ITEMS = 20
MAX_EXCERPT_CHARS = 1200


def _record_time(value):
    try:
        return parse_temporal_timestamp(value, field='recorded_at')
    except (TypeError, ValueError):
        return None


def _first_body_block(text, *, max_chars=MAX_EXCERPT_CHARS):
    """Keep an intact paragraph/list/code block, including its qualifications.

    A long overview block is skipped rather than shortened. Verification-bound
    candidate generation can request an intact block with max_chars=None.
    This deliberately makes no language-dependent inference about its meaning.
    """
    lines, offset = _frontmatter_lines(text)
    # Capture pages wrap the retained observation in routing metadata. Navigate
    # that known wrapper without asking a language parser to infer its claims.
    for index in range(offset, len(lines)):
        label = re.sub(r'^#{1,6}\s*', '', lines[index].strip()).rstrip(':').casefold()
        if label == 'capture draft':
            offset = index + 1
            break
    start = None
    fenced = False
    for index in range(offset, len(lines) + 1):
        line = lines[index] if index < len(lines) else ''
        stripped = line.strip()
        heading = bool(re.match(r'^#{1,6}\s', stripped)) and not fenced
        if start is not None and (not stripped or heading) and not fenced:
            block = ''.join(lines[start:index])
            navigation = all(re.fullmatch(r'(?:Related:\s*)?(?:\[\[.*?\]\]\s*)+', row.strip())
                             for row in lines[start:index])
            if (max_chars is None or len(block) <= max_chars) and not navigation:
                return start + 1, index
            start = None
        if heading or not stripped:
            continue
        if start is None:
            start = index
        if stripped.startswith(('```', '~~~')):
            fenced = not fenced
    return None


def allows_context(source):
    return (source['metadata'].get('privacy', 'personal') in {'personal', 'public'}
            and source['metadata'].get('review_required', 'false').casefold() == 'false'
            and not sensitive_text(source['text']))


def build_evidence_overview(documents, selection, *, as_of, limit, citations):
    """Select source records independently of sparse structured-claim extraction."""
    candidates = {item['path']: item for item in [*selection['current'], *selection['historical']]}
    instant = _record_time(as_of)
    records = []
    for source in documents:
        path = source['path']
        metadata = source['metadata']
        if (not allows_context(source) or path in {'wiki/log.md', 'wiki/index.md'}
                or path.endswith('/index.md')):
            continue
        candidate = candidates.get(path, {})
        state = candidate.get('temporal_state', 'current_candidate')
        if state == 'future':
            continue
        effective_at = str(metadata.get('valid_from', ''))
        recorded_at = str(metadata.get('created', '') or effective_at)
        recorded_time = _record_time(recorded_at)
        # A creation date orders observations, never establishes factual validity.
        if not effective_at and instant and recorded_time and recorded_time > instant:
            continue
        if state == 'current_candidate' and not effective_at:
            state = 'undated'
        span = _first_body_block(source['text'])
        if span is None:
            continue
        page_type = str(metadata.get('type', ''))
        historical = (state not in {'current_candidate', 'undated'}
                      or page_type in {'log', 'retro', 'source'}
                      or metadata.get('status') in {'done', 'completed', 'closed', 'resolved'})
        kind = ('historical_record' if historical else
                'recorded_action' if page_type in {'task', 'commitment'} else
                'recorded_decision' if page_type == 'decision' else 'project_record')
        made = evidence_item(source, *span, kind=kind, effective_at=effective_at)
        if made is None:
            continue
        item, citation = made
        item.update(path=path, title=source['title'], page_type=page_type,
                    recorded_at=recorded_at, temporal_state=state, verification_state='unchecked')
        records.append((item, citation, recorded_time))
    # Observation recency is navigation only. It never resolves contradictory facts.
    records.sort(key=lambda row: (-(row[2].timestamp() if row[2] else float('-inf')), row[0]['path']))
    selected = records[:max(1, min(limit, MAX_OVERVIEW_ITEMS))]
    for _, citation, _ in selected:
        citations[citation['id']] = citation
    return {
        'status': 'unverified', 'reason': 'current_truth_not_verified',
        'items': [item for item, _, _ in selected], 'source_count': len(documents),
        'total_candidates': len(records), 'returned': len(selected),
        'truncated': len(records) > len(selected),
    }


def finalize_evidence_overview(context, result, expected_generation, *, safe_path):
    """Recheck exact selected bytes after any verifier/provider activity."""
    overview = result.get('evidence_overview')
    if overview is None:
        return result
    verification = result.get('verification', {})
    warnings = verification.get('warnings', [])
    if 'briefing_counterevidence_incomplete' in warnings:
        overview['reason'] = 'counterevidence_incomplete'
    elif verification.get('status') in {'unavailable', 'unchecked', 'disabled', 'pending'}:
        overview['reason'] = 'verification_' + verification['status']
    citations = {citation['id']: citation for citation in result['citations']}
    evidence = [*overview['items'], *(item for group in result.get('conflicts', []) for item in group['items'])]
    hashes = {citations[cid]['path']: citations[cid]['content_sha256']
              for item in evidence for cid in item['citation_ids']}
    with context.read_snapshot() as generation:
        changed = generation != expected_generation
        if not changed:
            try:
                changed = any(hashlib.sha256(safe_path(path).read_bytes()).hexdigest() != digest
                              for path, digest in hashes.items())
            except (OSError, ValueError):
                changed = True
    if changed:
        invalid_ids = {cid for item in evidence for cid in item['citation_ids']}
        if result.get('conflicts'):
            result['conflicts'] = []
            result['warnings'] = [w for w in result['warnings'] if not w.startswith('explicit_conflict:')]
            result['warnings'].append('conflict_source_changed')
            result['coverage']['truncated'] = True
        other_items = [item for section in ('current_decisions', 'next_actions', 'changes', 'open_questions')
                       for item in result.get(section, [])]
        other_items += verification.get('withheld_items', [])
        retained_ids = {cid for item in other_items for cid in item['citation_ids']}
        result['citations'] = [citation for citation in result['citations']
                               if citation['id'] not in invalid_ids or citation['id'] in retained_ids]
        overview.update(status='unavailable', reason='source_changed', items=[], returned=0, truncated=True)
        result['warnings'] = list(dict.fromkeys([*result['warnings'], 'overview_source_changed']))
    return result
