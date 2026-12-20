"""Pure evidence ordering; temporal eligibility is established by the caller."""
from __future__ import annotations

from typing import Any

from .temporal_selection import parse_temporal_timestamp


def ordered_evidence(
    items: list[tuple[str, int, dict[str, Any]]], *, recent_first: bool = False,
) -> list[dict[str, Any]]:
    """Deduplicate exact cited spans, not similarly worded facts from other pages.

    Current summaries favor recent *eligible* evidence. History stays chronological.
    Neither ordering nor deduplication establishes supersession or factual truth.
    """
    def key(entry):
        path, line, item = entry
        date = parse_temporal_timestamp(item.get('effective_at', ''), field='effective_at')
        instant = date.timestamp() if date else float('-inf')
        return (-instant if recent_first else instant, path, line, item['text'])

    result, seen = [], set()
    for _, _, item in sorted(items, key=key):
        identity = (tuple(sorted(item['citation_ids'])), item['text'], item['kind'])
        if not recent_first:
            identity += (item.get('effective_at', ''),)
        if identity not in seen:
            seen.add(identity)
            result.append(item)
    return result


def diverse_evidence(items, citations):
    """Stable source rounds: every document gets a turn before second fragments.

    Input already establishes recency and admissibility; this cannot make a
    source eligible. All original citations remain attached to the exact item.
    """
    counts = {}
    rounds = []
    for position, item in enumerate(items):
        paths = tuple(sorted({citations[cid]['path'] for cid in item['citation_ids']}))
        round_number = max((counts.get(path, 0) for path in paths), default=0)
        rounds.append((round_number, position, item))
        for path in paths:
            counts[path] = round_number + 1
    return [item for _, _, item in sorted(rounds, key=lambda row: row[:2])]
