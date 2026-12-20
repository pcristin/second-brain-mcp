"""Private-safe health summary for canonical connector event envelopes."""

from __future__ import annotations

from itertools import islice
from pathlib import Path
from typing import Any

from .connector_events import (
    EVENT_SCHEMA_VERSION,
    PROJECTION_VERSION,
    load_envelope,
)

CONNECTOR_HEALTH_FILE_LIMIT = 10_000
CONNECTOR_HEALTH_MAX_FILE_BYTES = 1024 * 1024


def connector_event_health(root: Path) -> dict[str, Any]:
    accepted = 0
    quarantined = 0
    invalid = 0
    scanned = 0
    truncated = False
    groups = (
        (root / "raw" / "events", "accepted"),
        (
            root / "raw" / "quarantine" / "connector-events",
            "quarantined",
        ),
    )
    for folder, expected_status in groups:
        if not folder.exists():
            continue
        remaining = max(
            0,
            CONNECTOR_HEALTH_FILE_LIMIT - scanned,
        )
        paths = list(
            islice(
                folder.rglob("*.json"),
                remaining + 1,
            )
        )
        if len(paths) > remaining:
            truncated = True
            paths = paths[:remaining]
        for path in paths:
            scanned += 1
            try:
                if path.stat().st_size > CONNECTOR_HEALTH_MAX_FILE_BYTES:
                    raise ValueError("connector envelope is oversized")
                envelope = load_envelope(path)
                if envelope["status"] != expected_status:
                    raise ValueError("connector envelope status mismatch")
            except (OSError, ValueError):
                invalid += 1
                continue
            if expected_status == "accepted":
                accepted += 1
            else:
                quarantined += 1
        if truncated:
            break
    return {
        "ok": invalid == 0 and not truncated,
        "schema_version": EVENT_SCHEMA_VERSION,
        "projection_version": PROJECTION_VERSION,
        "accepted": accepted,
        "quarantined": quarantined,
        "invalid_envelopes": invalid,
        "scanned_envelopes": scanned,
        "scan_limit": CONNECTOR_HEALTH_FILE_LIMIT,
        "scan_truncated": truncated,
    }
