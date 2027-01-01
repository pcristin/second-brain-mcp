"""Language-independent draft claims, admitted only into the verifier path."""
from .briefing_overview import _first_body_block
from .project_briefing_content import _add_item, _candidate_claims, _eligible_spans
from .temporal_selection import parse_temporal_timestamp


def recorded_decision_candidates(candidates, sources, citations, *, as_of, conflicted):
    rows = []
    instant = parse_temporal_timestamp(as_of, field='as_of')
    for candidate in candidates:
        source = sources.get(candidate['path'])
        if source is None:
            continue
        metadata = source['metadata']
        if (metadata.get('type', '').casefold() != 'decision' or not metadata.get('valid_from')
                or metadata.get('status', 'active').casefold() not in {'current', 'active', 'superseded'}):
            continue
        claims = _candidate_claims(candidate)
        if claims:
            # Reuse the established temporal/conflict/citation policy. A page
            # opening cannot bypass even one rejected claim on that page.
            admitted = list(_eligible_spans(claims, source, instant, conflicted, []))
            if len(admitted) != len(claims):
                continue
        span = _first_body_block(source['text'], max_chars=None)
        # A structured block already supplies its own exact claims.
        if span is not None and not any(c.get('source_span') and span[0] <= c['source_span'][0] <= span[1]
                                        for c in claims):
            _add_item(rows, citations, source, *span, kind='decision',
                      effective_at=metadata['valid_from'])
    return rows
