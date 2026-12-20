"""Lossless removal of resolved blocks from the live review inbox."""
from .gardening_renderers import review_records


def compact_reviews(inbox, archive):
    records=review_records(inbox,'reviews/inbox.md','')
    archived=review_records(archive,'reviews/resolved.md','')
    existing={r['block'].rstrip() for r in archived}
    resolved=[r for r in records if r['status']=='resolved']
    additions=[]
    for record in resolved:
        # Distinct receipts for the same identity are preserved, never overwritten.
        if record['block'].rstrip() not in existing:
            additions.append(record['block'])
            existing.add(record['block'].rstrip())
    for record in reversed(resolved):
        inbox=inbox[:record['start']]+inbox[record['end']:]
    if additions:
        offset=archived[0]['start'] if archived else len(archive)
        archive=(archive[:offset] or '# Resolved Reviews\n').rstrip()+'\n\n'+'\n\n'.join(additions)+'\n\n'+archive[offset:]
    return inbox,archive,{'moved':len(resolved),'archived_versions':len(additions)}
