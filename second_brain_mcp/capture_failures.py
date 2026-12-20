"""Fixed capture failure details without exception text or original contents."""
from contextlib import contextmanager
from dataclasses import dataclass
import sqlite3
import hashlib


@dataclass(frozen=True)
class CaptureFailure:
    stage: str
    retryable: bool
    evidence: dict | None
    durable: bool


@contextmanager
def capture_stage(stage, *, evidence=None, durable=False, root=None):
    try:
        yield
    except Exception as exc:
        # Preserve Python exception compatibility and the original stack for
        # private diagnostics. Only this typed, fixed vocabulary crosses MCP.
        if not isinstance(getattr(exc, '_capture_failure', None), CaptureFailure):
            if evidence is not None and not _still_retained(root, evidence):
                evidence = None
                durable = False
            retryable = isinstance(exc, (OSError, sqlite3.OperationalError)) and not isinstance(exc, PermissionError)
            if isinstance(exc, FileNotFoundError):
                retryable = False
            exc._capture_failure = CaptureFailure(stage, retryable, evidence, durable)
        raise


def _still_retained(root, evidence):
    """A failed registration may have discovered loss/tampering after retention."""
    if root is None:
        return False
    try:
        from .attributed_capture_store import _path, MAX_BYTES
        with _path(root, evidence['path']).open('rb') as handle:
            raw = handle.read(MAX_BYTES + 1)
        return len(raw) <= MAX_BYTES and hashlib.sha256(raw).hexdigest() == evidence['content_sha256']
    except (OSError, ValueError, KeyError, TypeError):
        return False


def failure_details(exc):
    detail = getattr(exc, '_capture_failure', None)
    if not isinstance(detail, CaptureFailure):
        return {}
    codes = {'retention': 'capture_retention_failed',
             'registration': 'capture_registration_failed',
             'review': 'capture_review_failed', 'recording': 'capture_recording_failed'}
    if detail.stage not in codes:
        return {}
    result = {'error_code': codes[detail.stage], 'failure_stage': detail.stage,
              'retryable': detail.retryable,
              'retry_instruction': ('Retry the exact same input and attribution.' if detail.retryable else
                                    'Inspect the retained source or vault health before retrying; do not change attribution.')}
    if detail.evidence is not None:
        evidence = detail.evidence
        committed = bool(evidence.get('commit', {}).get('committed'))
        result['capture_evidence'] = {key: evidence[key] for key in ('path', 'content_sha256', 'payload_sha256')}
        result['capture_evidence'].update(verified=False, commit={'committed': committed},
                                          embedding_refresh={'status': 'not_reported'})
        result['recording'] = {'status': 'retained_durable' if committed or detail.durable else 'retained_uncommitted',
                               'generated_draft_promoted': False}
    else:
        result['recording'] = {'status': 'unknown', 'generated_draft_promoted': False}
    return result
