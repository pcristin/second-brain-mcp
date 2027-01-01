"""Language-independent draft claims, admitted only into the verifier path."""
from .briefing_overview import _first_body_block
from .project_briefing_content import _add_item, _candidate_claims, _decision_claims


def recorded_decision_candidates(candidates, sources, citations, *, as_of, conflicted):
    rows = []
    for candidate in candidates:
        source = sources.get(candidate['path'])
        if source is None:
            continue
        metadata = source['metadata']
        if (metadata.get('type') != 'decision' or not metadata.get('valid_from')
                or metadata.get('status', 'active').casefold() not in {'current', 'active', 'superseded'}):
            continue
        claims = _candidate_claims(candidate)
        if claims:
            # Reuse the established temporal/conflict/citation policy. A page
            # opening cannot bypass even one rejected claim on that page.
            admitted = _decision_claims([candidate], sources, conflicted, {}, as_of, warnings=[])
            if len(admitted) != len(claims):
                continue
        span = _first_body_block(source['text'], max_chars=None)
        if span is not None:
            _add_item(rows, citations, source, *span, kind='decision',
                      effective_at=metadata['valid_from'])
    return rows
