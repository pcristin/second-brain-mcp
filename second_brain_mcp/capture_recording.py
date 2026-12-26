"""Lossless recording and explicitly requested review are independent outcomes.

No generated draft becomes a canonical assertion. Raw evidence stays untrusted;
normal recall may expose it only through its attributed, non-verification channel.
"""
from datetime import datetime, timezone
from .reviews import project_line, review_blocks, review_heading_title, review_items, review_id_for_entry, review_project
from .project_writes import check_locked
from .triage_save_events import git_bytes, head_revision
from .trust_policy import PROTECTED_TYPES
from .memory_operations import FileChange, apply_operation
from .memory_operation_journal import sha256
from .capture_failures import capture_stage


def _requested_review(vault, request, evidence, kind):
    """One original-bound obligation, including crash/retry and completed retries."""
    identity = evidence['payload_sha256']
    title = 'Captured input review ' + identity
    content = (
        'Review obligation: ' + kind + '\n'
        'Original input and intent: ' + evidence['path'] + '\n'
        'Exact source SHA256: ' + evidence['content_sha256'] + '\n'
        'Capture payload SHA256: ' + identity + '\n'
        'Recording is complete; the requested review is not performed by capture. '
        'Read the full original and intent before deciding. No factual claim is verified.'
    )
    with vault._canonical_mutation_lock():
        binding = check_locked(vault.root)
        project_id = binding.project_id if binding else ""
        if request.approved_project_id != project_id:
            raise ValueError("capture review project changed")
        inbox = vault.root / 'reviews/inbox.md'
        if inbox.exists():
            raw = inbox.read_bytes()
            matching = [block for heading, block in review_blocks(raw.decode())
                        if review_heading_title(heading) == title]
            if matching:
                if len(matching) != 1 or review_project(matching[0]) != project_id:
                    raise ValueError('capture review project changed')
                items = review_items(matching[0], default_status='unresolved')
                if len(items) != 1 or items[0]['context'].strip() != content.strip():
                    raise ValueError('capture review binding changed')
                if git_bytes(vault.root, ['show', 'HEAD:reviews/inbox.md']) != raw:
                    raise ValueError('capture review is not committed')
                item = items[0]
                return {'status': 'pending' if item['status'] == 'unresolved' else item['status'],
                        'kind': kind, 'review_id': item['review_id'], 'path': 'reviews/inbox.md',
                        'replayed': True, 'commit': {'committed': True, 'rev': head_revision(vault.root)}}
        now = datetime.now(timezone.utc).isoformat()
        heading = f'[{now}] {title}'
        review_id = review_id_for_entry(heading, content, request.privacy)
        context = content.rstrip().replace('\n', '\n  ')
        entry = (f'\n## {heading}\n\n- Review ID: {review_id}\n'
                 f'{project_line(project_id)}'
                 f'- Status: unresolved\n- Privacy: {request.privacy}\n- Context: {context}\n')
        log = (f'\n## [{now}] review | {title}\n\n- Updated: `reviews/inbox.md`\n'
               '- Notes: saved through second-brain MCP.\n')
        changes = []
        for path, initial, suffix in [('reviews/inbox.md', '# Review Inbox\n', entry),
                                      ('wiki/log.md', '# Log\n', log)]:
            target = vault.root / path
            before = target.read_bytes() if target.exists() else None
            changes.append(FileChange(path, sha256(before) if before is not None else None,
                                      (before if before is not None else initial.encode()) + suffix.encode()))
        # Use the existing journal/CAS engine: a process death before or after
        # Git publication is recovered before any subsequent canonical mutation.
        operation = apply_operation(vault.root, operation_id=sha256(('capture-review:' + identity).encode()),
                                    kind='capture_review', changes=changes,
                                    metadata={'reason': 'capture_requested_review', 'payload_sha256': identity},
                                    save_event_vault=vault, _lock_held=True)
        if operation['outcome'] != 'applied':
            raise RuntimeError('capture review transaction failed: ' + str(operation.get('conflicts', [])))
        return {'status': 'pending', 'kind': kind, 'review_id': review_id,
                'path': 'reviews/inbox.md', 'replayed': False,
                'commit': {'committed': True, 'rev': operation['commit']}}



def record_capture(vault, *, request, references, evidence):
    reasons = []
    if request.privacy == 'sensitive':
        reasons.append('sensitive_privacy')
    if request.trust_zone.casefold() in {'protected', 'external', 'untrusted'}:
        reasons.append('restricted_trust')
    if request.page_type in PROTECTED_TYPES:
        reasons.append('protected_page_type')
    if request.purpose == 'request_review':
        reasons.append('explicit_review_request')
    committed = bool(evidence['commit'].get('committed'))
    registration = None
    if not set(reasons) - {'explicit_review_request'}:
        from .attributed_capture_store import register_record
        with vault._canonical_mutation_lock(), capture_stage('registration', evidence=evidence, root=vault.root):
            registration = register_record(vault.root, evidence)
    durable = committed or bool(registration and registration['registered'])
    requested = {'status': 'not_requested', 'kind': 'none'}
    if reasons:
        with capture_stage('review', evidence=evidence, durable=durable, root=vault.root):
            requested = _requested_review(vault, request, evidence,
                                          'requested_review' if request.purpose == 'request_review' else 'policy_review')
    refresh = evidence.get('embedding_refresh', {})
    degraded_reasons = ([] if durable else ['source_not_committed'])
    if refresh.get('ok') is False:
        degraded_reasons.append('embedding_refresh_failed')
    result = {
        'action': 'review' if reasons else 'recorded',
        'outcome': 'routed_review' if reasons else 'recorded_unverified',
        'path': evidence['path'], 'capture_evidence': evidence, 'commit': evidence['commit'],
        'recording': {'status': 'complete' if durable else 'retained_uncommitted',
                      'format': 'original_capture', 'generated_draft_promoted': False,
                      'durable_receipt': registration},
        'verification': {'status': 'unchecked', 'facts_externally_verified': False,
                         'eligible_for_verification': False},
        'requested_action': requested,
        'review_required': requested['status'] == 'pending', 'routing_reasons': reasons,
        'decision_reason': 'Original input retained; no claim, decision or underlying task was completed by recording.',
        'retrieval': {'channel': 'attributed_context', 'canonical': False,
                      'eligible': durable and not set(reasons) - {'explicit_review_request'}},
        'degraded': bool(degraded_reasons), 'degraded_reasons': degraded_reasons,
        'embedding_refresh': refresh,
    }
    if references.legacy_used:
        result['deprecations'] = ['sources is deprecated; use source_paths and source_uris']
    return result
