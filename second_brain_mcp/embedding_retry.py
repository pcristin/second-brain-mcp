"""Sanitized failure boundary and bounded, persistent embedding retry policy."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import socket
import ssl
import sqlite3
import urllib.error

from .embedding_lineage import EmbeddingLineage

MAX_FAILURES = 5
MAX_DELAY_SECONDS = 900


@dataclass(frozen=True)
class EmbeddingFailure:
    code: str
    retryable: bool
    retry_after_seconds: int = 0


class ProviderRequestError(ValueError):
    def __init__(self, failure: EmbeddingFailure, status: int):
        self.failure = failure
        self.status = status
        super().__init__(f"OpenAI request failed: HTTP {status} ({failure.code})")


def http_failure(status: int, body: str, retry_after: str = '') -> EmbeddingFailure:
    try:
        code = json.loads(body).get('error', {}).get('code')
    except (ValueError, AttributeError, TypeError):
        code = None
    if status == 429 and code in {'insufficient_quota', 'billing_hard_limit_reached'}:
        return EmbeddingFailure('quota', False)
    if status == 401:
        return EmbeddingFailure('authentication', False)
    if status == 403:
        return EmbeddingFailure('permission', False)
    try:
        delay = min(MAX_DELAY_SECONDS, max(0, int(retry_after)))
    except (ValueError, TypeError, OverflowError):
        delay = 0
    if status == 429:
        return EmbeddingFailure('rate_limit', True, delay)
    if status in {408, 409} or 500 <= status <= 599:
        return EmbeddingFailure('provider_unavailable', True, delay)
    return EmbeddingFailure('invalid_request', False)


def classify_failure(exc: Exception) -> EmbeddingFailure:
    if isinstance(exc, ProviderRequestError):
        return exc.failure
    cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(cause, ssl.SSLCertVerificationError):
        return EmbeddingFailure('tls_certificate', False)
    if isinstance(cause, socket.gaierror):
        return EmbeddingFailure('dns', True)
    if isinstance(cause, TimeoutError):
        return EmbeddingFailure('timeout', True)
    if isinstance(cause, ConnectionError):
        return EmbeddingFailure('connection', True)
    if isinstance(exc, urllib.error.URLError):
        return EmbeddingFailure('transport', True)
    if isinstance(exc, (ValueError, TypeError, KeyError)):
        return EmbeddingFailure('invalid_configuration_or_response', False)
    return EmbeddingFailure('unknown', False)


@dataclass(frozen=True)
class RetryDecision:
    status: str
    failure_count: int
    next_attempt_at: str = ''
    failure_code: str = ''


def decide_retry(failure: EmbeddingFailure, previous_failures: int, now: datetime) -> RetryDecision:
    count = previous_failures + 1
    if not failure.retryable or count >= MAX_FAILURES:
        return RetryDecision('failed', count, failure_code=failure.code)
    delay = max(min(MAX_DELAY_SECONDS, 60 * (2 ** (count - 1))), failure.retry_after_seconds)
    return RetryDecision('retry_wait', count, (now + timedelta(seconds=delay)).isoformat(), failure.code)


def result_failure(result: dict, exc: Exception | None = None) -> EmbeddingFailure | None:
    if exc is not None:
        return classify_failure(exc)
    if not result.get('failed', 0):
        return None
    return EmbeddingFailure(
        str(result.get('failure_code', 'unknown')),
        result.get('retryable_failures', 0) == result['failed'],
        int(result.get('retry_after_seconds', 0)),
    )


def recover_legacy_failures(
    conn: sqlite3.Connection,
    lineage: EmbeddingLineage,
    model: str,
    dimensions: int,
    now: datetime,
) -> None:
    """Schedule at most one legacy job, once, only with explicit transport evidence.

    Every job indexes current missing chunks, so replaying all historical failures
    duplicates work. Never revive a legacy failure behind newer completed work.
    """
    target = (lineage.provider, lineage.space_id, model, dimensions)
    latest = conn.execute('''SELECT id, status, result_json, legacy_retry_checked FROM embedding_jobs
        WHERE provider=? AND space_id=? AND model=? AND dimensions=? ORDER BY id DESC LIMIT 1''', target).fetchone()
    conn.execute("UPDATE embedding_jobs SET legacy_retry_checked=1 WHERE status='failed' AND legacy_retry_checked=0")
    active = conn.execute("SELECT 1 FROM embedding_jobs WHERE status IN ('queued', 'running', 'retry_wait') AND provider=? AND space_id=? AND model=? AND dimensions=? LIMIT 1", target).fetchone()
    if active or not latest or latest[1] != 'failed' or latest[3]:
        return
    try:
        result = json.loads(latest[2])
        failures = result.get('failures', [])
        recoverable = bool(failures) and len(failures) == result.get('failed') and all(f.get('error') in {'embedding failure: URLError', 'embedding failure: TimeoutError', 'embedding failure: ConnectionError'} for f in failures)
    except (ValueError, TypeError, AttributeError):
        recoverable = False
    if recoverable:
        due = (now + timedelta(seconds=60)).isoformat()
        conn.execute("UPDATE embedding_jobs SET status='retry_wait', retry_count=1, next_attempt_at=?, failure_code='legacy_transport', updated_at=? WHERE id=?", (due, now.isoformat(), latest[0]))
