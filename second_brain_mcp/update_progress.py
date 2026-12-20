"""Explicit successor progress. Preserve source authority and attribution verbatim."""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import unquote, urlsplit

from .frontmatter import yaml_scalar
from .memory_validation import classify_sources
from .sensitive_material import SENSITIVE_RE
from .temporal_selection import (
    frontmatter_path_list,
    normalize_temporal_timestamp,
    parse_temporal_timestamp,
)
from .trust_policy import TrustZone, trust_zone_for_path

PROGRESS = ("active", "paused", "blocked", "done", "resolved")
INVALID = "invalid progress. Check status, observed_at and additional_sources without credentials"
UNSAFE = "progress requires a single current trusted page in the same scope with unambiguous metadata"


def progress_fields(status, observed_at, additional_sources):
    fields = {}
    try:
        if status is not None:
            if status not in PROGRESS:
                raise ValueError
            fields["status"] = status
        if observed_at is not None:
            fields["observed_at"] = normalize_temporal_timestamp(observed_at, field="observed_at")
        if additional_sources:
            if not isinstance(additional_sources, list) or len(additional_sources) > 20:
                raise ValueError
            for url in additional_sources:
                if not isinstance(url, str) or len(url) > 2048 or any(c.isspace() for c in url):
                    raise ValueError
                parsed = urlsplit(url)
                if (
                    parsed.username is not None
                    or parsed.query
                    or parsed.fragment
                    or "\\" in url
                    or not url.isprintable()
                    or SENSITIVE_RE.search(unquote(url))
                ):
                    raise ValueError
            fields["additional_sources"] = list(classify_sources(source_uris=additional_sources).uris)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(INVALID) from None
    return fields


def apply_progress(predecessors, scope, fields):
    """Called only after ordinary predecessor checks. Nothing here grants write authority."""
    page = predecessors[0]
    meta = page["metadata"]
    if (
        len(predecessors) != 1
        or page["scope"] != scope
        or page["superseded_by"]
        or meta.get("retracted_at")
        or meta.get("status") in {"draft", "archived"}
        or trust_zone_for_path(page["path"], meta) not in (TrustZone.CANONICAL, TrustZone.REVIEWED)
    ):
        raise ValueError(UNSAFE)
    result = dict(page["inherited"])
    if "observed_at" in fields:
        old = parse_temporal_timestamp(meta.get("observed_at"), field="observed_at")
        new = parse_temporal_timestamp(fields["observed_at"], field="observed_at")
        if new > datetime.now(UTC) or (old and new < old):
            raise ValueError(INVALID)
    for key in ("status", "observed_at"):
        if key not in fields:
            continue
        block = result.get(key, "").rstrip()
        if "\n" in block or (key in meta and not block):
            raise ValueError(UNSAFE)
        result[key] = f"{key}: {yaml_scalar(fields[key])}"
    if "additional_sources" in fields:
        result["sources"] = _append_sources(
            result.get("sources", "sources:"), fields["additional_sources"]
        )
    return result


def _append_sources(block, extra):
    """Keep prior references intact. Decline unknown representations instead of guessing."""
    from json import dumps, loads

    lines = block.rstrip().splitlines()
    first = lines[0].partition(":")[2].strip()
    if first:
        try:
            values = loads(first)
        except ValueError:
            raise ValueError(UNSAFE) from None
        if len(lines) != 1 or not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise ValueError(UNSAFE)
        values.extend(v for v in extra if v not in values)
        if len(values) > 20:
            raise ValueError(UNSAFE)
        return "sources: " + dumps(values, ensure_ascii=False)
    if any(not line.startswith("  - ") for line in lines[1:]):
        raise ValueError(UNSAFE)
    prior = frontmatter_path_list("---\n" + block + "\n---\n", "sources")
    lines.extend("  - " + yaml_scalar(v) for v in extra if v not in prior)
    if len(lines) > 21:
        raise ValueError(UNSAFE)
    return "\n".join(lines)
