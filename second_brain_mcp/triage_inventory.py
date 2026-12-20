"""Read-only inventory: jobs, inbox entries and factual claims are different units."""
import json

from .reviews import review_items


def review_inventory(root, store=None):
    path = root / 'reviews/inbox.md'
    text = path.read_text(encoding='utf-8') if path.exists() else ''
    entries = review_items(text, default_status='unresolved')
    unresolved = [entry for entry in entries if entry['status'] == 'unresolved']
    pending_reviews = set()
    if store is not None:
        with store.connection() as db:
            for row in db.execute("SELECT data FROM jobs WHERE state='pending_review'"):
                review_id = json.loads(row['data']).get('review_id')
                if review_id:
                    pending_reviews.add(review_id)
    linked = sum(entry['review_id'] in pending_reviews for entry in unresolved)
    return {
        'unresolved_inbox_entries': len(unresolved),
        'unresolved_with_pending_job': linked,
        'unresolved_without_pending_job': len(unresolved) - linked,
        'resolved_inbox_entries': sum(entry['status'] == 'resolved' for entry in entries),
        'unverified_claims': None,
        'claim_inventory_status': 'not_measured',
        'external_work_authorization_assessed': False,
        'notice': 'Job counts describe memory review work, not factual verification. '
                  'Inbox entries without pending jobs may require separate review. '
                  'Administrative closure does not verify retained claims or authorize external work.',
    }
