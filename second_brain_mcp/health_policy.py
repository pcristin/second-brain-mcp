"""Pure classification rules for user-facing service health."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

DEFAULT_BACKUP_MAX_AGE_SECONDS = 129600


def health_attention(reasons, embedding_queue, *, now=None):
    """Keep observed degradation visible without calling every unknown an owner task."""
    current=now or datetime.now(timezone.utc)
    progressing=False
    if embedding_queue.get('retry_wait', 0):
        try:
            due = datetime.fromisoformat(embedding_queue['next_attempt_at'].replace('Z', '+00:00'))
            progressing = 0 <= (due-current).total_seconds() <= 960
        except (KeyError, AttributeError, TypeError, ValueError):
            pass
    for job in embedding_queue.get('recent',[]):
        if job.get('status') not in {'queued','running'}:continue
        try:
            updated=datetime.fromisoformat(job['updated_at'].replace('Z','+00:00'))
            age=(current-updated).total_seconds()
            progressing=progressing or 0<=age<=600
        except (KeyError,TypeError,ValueError):continue
    # Failed rows are retained history; a current batch covers all pending chunks.
    # Terminal failure is actionable when no bounded live recovery remains.
    recovering=[];unverified=[];actionable=[]
    for reason in reasons:
        if reason in {'slo_insufficient_data','slo_status_unknown','triage_integrity_check_deferred'}:
            unverified.append(reason)
        elif progressing and reason in {'retrieval_stale','vectors_pending'}:
            recovering.append(reason)
        else:actionable.append(reason)
    guidance=[]
    if recovering:guidance.append('Background indexing is progressing; recheck after the current batch.')
    if unverified:guidance.append('Evidence is incomplete; retain the uncertainty. Do not generate traffic or approve claims to clear it.')
    if actionable:guidance.append('Investigate the listed faults and exhaust safe recovery before requesting a consequential owner decision.')
    return {'action_required':bool(actionable),'actionable_reasons':actionable,
            'recovering_reasons':recovering,'unverified_reasons':unverified,'guidance':guidance}


def backup_age_limit(raw_value: str | None) -> tuple[int, bool]:
    """Parse the configured backup age budget, falling back safely on errors."""
    raw = str(raw_value or "").strip()
    if not raw:
        return DEFAULT_BACKUP_MAX_AGE_SECONDS, True
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_BACKUP_MAX_AGE_SECONDS, False
    if value <= 0:
        return DEFAULT_BACKUP_MAX_AGE_SECONDS, False
    return value, True


def backup_timestamp_age(
    created_at: str,
    now: datetime | None = None,
) -> tuple[int | None, bool]:
    """Parse a UTC backup timestamp, rejecting malformed or far-future values."""
    try:
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None, False
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    delta = (
        current.astimezone(timezone.utc) - created.astimezone(timezone.utc)
    ).total_seconds()
    if delta < -300:
        return None, False
    return max(0, int(delta)), True


def backup_is_fresh(backup: dict[str, Any]) -> bool:
    """Return whether a configured backup timestamp is within its age budget."""
    age = backup.get("age_seconds")
    max_age = backup.get("max_age_seconds")
    if (
        not backup.get("timestamp_valid")
        or isinstance(age, bool)
        or not isinstance(age, (int, float))
        or isinstance(max_age, bool)
        or not isinstance(max_age, (int, float))
        or max_age <= 0
    ):
        return False
    return 0 <= age <= max_age


def classify_health(
    *,
    retrieval_available: bool,
    retrieval_fresh: bool,
    pending_embeddings: int,
    missing_config: bool,
    backup: dict[str, Any],
    slo_status: str,
    connector_ok: bool,
) -> dict[str, Any]:
    """Classify service health while separating availability from freshness."""
    if not retrieval_available:
        return {
            "status": "unhealthy",
            "available": False,
            "reasons": ["retrieval_unavailable"],
        }

    reasons: list[str] = []
    if not retrieval_fresh:
        reasons.append("retrieval_stale")

    if pending_embeddings > 0:
        reasons.append("vectors_pending")
    if missing_config:
        reasons.append("embedding_config_missing")

    if backup.get("configured"):
        if not backup.get("restore_ready"):
            reasons.append("backup_missing")
        elif not backup.get("max_age_valid", True):
            reasons.append("backup_age_limit_invalid")
        elif not backup.get("timestamp_valid") or backup.get("age_seconds") is None:
            reasons.append("backup_timestamp_invalid")
        elif backup.get("age_seconds") < 0:
            reasons.append("backup_timestamp_invalid")
        elif not backup_is_fresh(backup):
            reasons.append("backup_stale")

    offhost = backup.get('offhost', {})
    if offhost.get('configured'):
        reasons.extend(offhost.get('reasons', []))

    if not connector_ok:
        reasons.append("connector_unavailable")

    # Low traffic is expected on personal servers. Sample counts and unmet
    # minimums stay visible under reliability.slo until a check can be scored.
    if slo_status == "failing":
        reasons.append("slo_failing")
    elif slo_status not in ("passing", "insufficient_data"):
        reasons.append("slo_status_unknown")

    return {
        "status": "degraded" if reasons else "healthy",
        "available": True,
        "reasons": reasons,
    }
