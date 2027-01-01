"""Pure temporal selection and bounded traversal of explicit memory links."""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import date, datetime, time, timezone
from decimal import Decimal
import json
from pathlib import PurePosixPath
import re
from typing import Any, Callable
import unicodedata

from .memory_capture import claim_values_conflict


TRUSTED_SUPERSESSION_ZONES = {"canonical", "reviewed"}
INACTIVE_STATUSES = {"archived", "retracted", "withdrawn", "deleted"}
MAX_TEMPORAL_CHAIN_NODES = 64


def parse_temporal_timestamp(value: Any, *, field: str) -> datetime | None:
    """Parse ISO dates/datetimes as UTC; naive datetimes are interpreted as UTC."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, time.min)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.combine(date.fromisoformat(text), time.min)
        except ValueError:
            try:
                parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
            except ValueError as exc:
                raise ValueError(f"{field} must be an ISO date or datetime") from exc
    else:
        raise ValueError(f"{field} must be an ISO date or datetime")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def normalize_temporal_timestamp(value: Any, *, field: str) -> str:
    parsed = parse_temporal_timestamp(value, field=field)
    if parsed is None:
        raise ValueError(f"{field} is required")
    return parsed.isoformat().replace("+00:00", "Z")


def normalize_path_list(value: Any) -> list[str]:
    """Normalize legacy scalar supersession paths and structured lists."""
    values: list[Any]
    if isinstance(value, (list, tuple, set)):
        values = list(value)
    elif value is None:
        values = []
    elif isinstance(value, str):
        text = value.strip()
        if not text or text in {"[]", "null", "None"}:
            values = []
        elif text.startswith("[") and text.endswith("]"):
            try:
                decoded = json.loads(text)
            except json.JSONDecodeError:
                decoded = _split_inline_path_list(text[1:-1])
                values = decoded if decoded is not None else [text]
            else:
                values = decoded if isinstance(decoded, list) else [text]
        elif "\n" in text:
            values = [line.strip().removeprefix("-").strip() for line in text.splitlines()]
        else:
            values = [text]
    else:
        values = [value]
    result, seen = [], set()
    for item in values:
        path = str(item).strip().strip("\"'")
        if path and path not in seen:
            seen.add(path)
            result.append(path)
    return result


def _split_inline_path_list(text: str) -> list[str] | None:
    """Read the simple inline YAML path lists used by legacy frontmatter."""
    values: list[str] = []
    current: list[str] = []
    quote: str | None = None
    escaped = False
    for character in text:
        if quote is not None:
            current.append(character)
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == quote:
                quote = None
        elif character in {"'", '"'}:
            quote = character
            current.append(character)
        elif character == ",":
            values.append("".join(current).strip())
            current = []
        else:
            current.append(character)
    if quote is not None:
        return None
    tail = "".join(current).strip()
    if tail or values:
        values.append(tail)
    return [value.strip().strip("\"'") for value in values if value.strip()]


def frontmatter_path_list(text: str, key: str) -> list[str]:
    """Read scalar or YAML block-list links without rewriting legacy pages."""
    if not text.startswith("---\n"):
        return []
    end = text.find("\n---\n", 4)
    if end < 0:
        return []
    lines = text[4:end].splitlines()
    values: list[str] = []
    collecting = False
    for line in lines:
        if not line.startswith((" ", "\t")) and ":" in line:
            collecting = False
            field, raw = line.split(":", 1)
            if field.strip() == key:
                raw = raw.strip()
                if raw:
                    values.extend(normalize_path_list(raw))
                else:
                    collecting = True
            continue
        if collecting:
            item = line.strip()
            if item.startswith("-"):
                values.extend(normalize_path_list(item[1:].strip()))
            elif item:
                collecting = False
    return normalize_path_list(values)


def expand_temporal_chain(
    candidates: list[dict[str, Any]],
    load_candidate: Callable[[str], dict[str, Any] | None],
    *,
    max_nodes: int = MAX_TEMPORAL_CHAIN_NODES,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Fetch only explicitly linked paths, bounded to 64 unique page nodes."""
    limit = max(1, min(int(max_nodes), MAX_TEMPORAL_CHAIN_NODES))
    result: dict[str, dict[str, Any]] = {}
    queue: deque[str] = deque()
    warnings: list[str] = []
    for candidate in candidates:
        path = str(candidate.get("path", ""))
        if path and path not in result:
            if len(result) >= limit:
                warnings.append("supersession_traversal_limit:64")
                break
            result[path] = _normalize_candidate(candidate)
            queue.extend(_candidate_links(candidate))
    visited = set(result)
    while queue:
        path = queue.popleft()
        if path in visited:
            continue
        visited.add(path)
        if not _valid_wiki_path(path):
            warnings.append(f"invalid_link_target:{path}")
            continue
        if len(result) >= limit:
            warnings.append("supersession_traversal_limit:64")
            break
        loaded = load_candidate(path)
        if loaded is None:
            warnings.append(f"missing_link_target:{path}")
            continue
        loaded_path = str(loaded.get("path", ""))
        if loaded_path != path:
            warnings.append(f"link_target_mismatch:{path}")
            continue
        normalized = _normalize_candidate(loaded)
        result[path] = normalized
        queue.extend(_candidate_links(normalized))
    return list(result.values()), _dedupe(warnings)


def select_current(
    candidates: list[dict[str, Any]],
    *,
    as_of: str,
    scope: str,
) -> dict[str, list[dict[str, Any]]]:
    """Select effective records without using recency as a supersession rule."""
    instant = parse_temporal_timestamp(as_of, field="as_of")
    if instant is None:
        raise ValueError("as_of is required")
    if not isinstance(scope, str) or (scope and scope != scope.strip()):
        raise ValueError("scope must be an exact string")

    warnings: list[str] = []
    normalized: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for item in candidates:
        if not isinstance(item, dict):
            warnings.append("invalid_candidate")
            continue
        path = str(item.get("path", ""))
        if not path:
            warnings.append("candidate_missing_path")
            continue
        if path in seen_paths:
            warnings.append(f"duplicate_candidate:{path}")
            continue
        seen_paths.add(path)
        candidate = _normalize_candidate(item)
        candidate_scope = str(candidate.get("scope", ""))
        if scope and candidate_scope != scope:
            continue
        normalized.append(candidate)

    by_path = {str(item["path"]): item for item in normalized}
    edges, edge_warnings = _supersession_edges(normalized, by_path)
    warnings.extend(edge_warnings)
    cycle_nodes = _cycle_nodes(edges)
    for path in sorted(cycle_nodes):
        warnings.append(f"supersession_cycle:{path}")

    effective_ends: dict[str, datetime] = {}
    for predecessor_path, successor_path in edges:
        predecessor = by_path[predecessor_path]
        successor = by_path[successor_path]
        successor_status = str(successor.get("status", "active")).strip().casefold()
        if successor_status in INACTIVE_STATUSES:
            continue
        old_end = parse_temporal_timestamp(predecessor.get("valid_until"), field="valid_until")
        successor_start = parse_temporal_timestamp(successor.get("valid_from"), field="valid_from")
        if old_end is None and successor_start is not None:
            effective_ends[predecessor_path] = min(
                effective_ends.get(predecessor_path, successor_start),
                successor_start,
            )
        elif old_end is None and successor_start is None:
            warnings.append(f"missing_transition_date:{predecessor_path}:{successor_path}")
        elif old_end is not None and successor_start is not None and old_end != successor_start:
            warnings.append(f"supersession_boundary_mismatch:{predecessor_path}:{successor_path}")

    superseded_paths = {
        old_path
        for old_path, new_path in edges
        if _successor_is_effective(by_path[new_path], instant)
    }
    current: list[dict[str, Any]] = []
    historical: list[dict[str, Any]] = []
    for candidate in normalized:
        path = str(candidate["path"])
        status = str(candidate.get("status", "active")).strip().casefold()
        start = parse_temporal_timestamp(candidate.get("valid_from"), field="valid_from")
        end = parse_temporal_timestamp(candidate.get("valid_until"), field="valid_until")
        end = min(end, effective_ends[path]) if end is not None and path in effective_ends else effective_ends.get(path, end)
        state = "current"
        if status in INACTIVE_STATUSES or (status == "superseded" and end is None):
            state = status or "inactive"
        elif start is not None and instant < start:
            state = "future"
        elif end is not None and instant >= end:
            state = "past"
        elif path in superseded_paths:
            state = "superseded"
        if state == "current":
            if start is None or end is None:
                warnings.append(f"missing_temporal_bounds:{path}")
            # Extraction marks the page superseded as soon as a link is stored.
            # The dated selector has established it still applies at this instant.
            successors = candidate["superseded_by"]
            if successors and (end or any(
                target in by_path and by_path[target].get("valid_from")
                and by_path[target].get("scope") == candidate.get("scope")
                for target in successors
            )):
                candidate["claims"] = [
                    {**c, "status": "current"} if isinstance(c, dict) and c.get("status") == "superseded"
                    and c.get("extraction_activity") in {"deterministic:structured_block", "deterministic:sentence"}
                    else c for c in candidate["claims"]
                ]
            current.append(candidate)
        else:
            historical.append({**candidate, "temporal_state": state})

    conflicts = _explicit_conflicts(current, instant)
    warnings.extend(
        f"explicit_conflict:{item['scope']}:{item['subject']}:{item['relation']}"
        for item in conflicts
    )
    return {
        "current": current,
        "historical": historical,
        "conflicts": conflicts,
        "warnings": _dedupe(warnings),
    }


def _normalize_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(candidate)
    normalized["supersedes"] = normalize_path_list(candidate.get("supersedes"))
    normalized["superseded_by"] = normalize_path_list(candidate.get("superseded_by"))
    normalized["claims"] = list(candidate.get("claims") or [])
    return normalized


def _candidate_links(candidate: dict[str, Any]) -> list[str]:
    return [
        *_normalize_candidate(candidate)["supersedes"],
        *_normalize_candidate(candidate)["superseded_by"],
    ]


def _valid_wiki_path(path: str) -> bool:
    pure = PurePosixPath(path)
    return (
        not pure.is_absolute()
        and pure.as_posix() == path
        and pure.parts[:1] == ("wiki",)
        and len(pure.parts) >= 2
        and pure.suffix == ".md"
        and all(part not in {"", ".", ".."} for part in pure.parts)
    )


def _supersession_edges(
    candidates: list[dict[str, Any]],
    by_path: dict[str, dict[str, Any]],
) -> tuple[set[tuple[str, str]], list[str]]:
    edges: set[tuple[str, str]] = set()
    warnings: list[str] = []
    for candidate in candidates:
        candidate_path = str(candidate["path"])
        for predecessor in candidate["supersedes"]:
            edge = (predecessor, candidate_path)
            if predecessor in by_path:
                edges.add(edge)
        for successor in candidate["superseded_by"]:
            if successor in by_path:
                edges.add((candidate_path, successor))
    accepted = set()
    for old_path, new_path in edges:
        predecessor = by_path[old_path]
        successor = by_path[new_path]
        if not successor.get("can_supersede", True):
            continue
        old_scope = str(predecessor.get("scope", ""))
        new_scope = str(successor.get("scope", ""))
        if old_scope != new_scope:
            warnings.append(f"cross_scope_supersession_ignored:{old_path}:{new_path}")
            continue
        old_zone = str(predecessor.get("trust_zone", "untrusted")).casefold()
        new_zone = str(successor.get("trust_zone", "untrusted")).casefold()
        if old_zone not in TRUSTED_SUPERSESSION_ZONES or new_zone not in TRUSTED_SUPERSESSION_ZONES:
            warnings.append(f"untrusted_supersession_ignored:{old_path}:{new_path}")
            continue
        accepted.add((old_path, new_path))
    return accepted, warnings


def _successor_is_effective(successor: dict[str, Any], instant: datetime) -> bool:
    status = str(successor.get("status", "active")).strip().casefold()
    if status in INACTIVE_STATUSES:
        return False
    start = parse_temporal_timestamp(successor.get("valid_from"), field="valid_from")
    return start is not None and start <= instant


def claim_literal(value: str) -> str:
    """Keep distinct scripts and punctuation when comparing recorded claims."""
    return " ".join(unicodedata.normalize("NFC", str(value)).casefold().split())


def _values_conflict(left: str, right: str) -> bool:
    # Compare literal counts and measurements only within the same unit.
    pattern = r"([+-]?[0-9]+(?:\.[0-9]+)?)( [a-z]+|%)?"
    a, b = re.fullmatch(pattern, left), re.fullmatch(pattern, right)
    if a and b and a[2] == b[2]:
        return Decimal(a[1]) != Decimal(b[1])
    return claim_values_conflict(left, right)


def current_claim(claim, instant):
    if (str(claim.get("status", "current")).casefold() not in {"current", "active"}
            or claim.get("record_status", "current") not in {"current", "active"}):
        return False
    starts = parse_temporal_timestamp(claim.get("valid_from"), field="claim.valid_from")
    ends = parse_temporal_timestamp(claim.get("valid_until"), field="claim.valid_until")
    return not (instant and ((starts and instant < starts) or (ends and instant >= ends)))


def _explicit_conflicts(
    candidates: list[dict[str, Any]],
    instant: datetime,
) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    subjects: dict[tuple[str, str, str], str] = {}
    for candidate in candidates:
        zone = str(candidate.get("trust_zone", "")).casefold()
        if zone not in TRUSTED_SUPERSESSION_ZONES:
            continue
        page_scope = str(candidate.get("scope", ""))
        path = str(candidate["path"])
        for claim in candidate.get("claims", []):
            if not isinstance(claim, dict) or not _is_explicit_claim(claim):
                continue
            if not current_claim(claim, instant):
                continue
            subject = str(claim.get("subject", "")).strip()
            relation = str(claim.get("relation", "")).strip().casefold().replace(" ", "_")
            value = str(claim.get("value", "")).strip()
            claim_scope = str(claim.get("scope") or page_scope)
            if not subject or not relation or not value:
                continue
            key = (
                claim_literal(subject),
                relation,
                claim_scope,
            )
            subjects.setdefault(key, subject)
            value_key = claim_literal(value)
            record = grouped[key].setdefault(
                value_key,
                {"value": value, "paths": []},
            )
            if path not in record["paths"]:
                record["paths"].append(path)

    conflicts = []
    for (subject_key, relation, scope), values_by_key in grouped.items():
        values = list(values_by_key)
        if len(values) < 2 or not any(
            _values_conflict(left, right)
            for index, left in enumerate(values)
            for right in values[index + 1 :]
        ):
            continue
        conflicts.append({
            "subject": subjects[(subject_key, relation, scope)],
            "relation": relation,
            "scope": scope,
            "values": sorted(values_by_key.values(), key=lambda item: item["value"].casefold()),
        })
    return sorted(conflicts, key=lambda item: (item["scope"], item["subject"], item["relation"]))


def _is_explicit_claim(claim: dict[str, Any]) -> bool:
    return bool(claim.get("explicit")) or str(claim.get("extraction_activity", "")) == "deterministic:structured_block"


def _cycle_nodes(edges: set[tuple[str, str]]) -> set[str]:
    outgoing: dict[str, set[str]] = defaultdict(set)
    for predecessor, successor in edges:
        outgoing[predecessor].add(successor)
    visiting: list[str] = []
    visiting_set: set[str] = set()
    visited: set[str] = set()
    cycles: set[str] = set()

    def visit(path: str) -> None:
        if path in visiting_set:
            cycles.update(visiting[visiting.index(path) :])
            return
        if path in visited:
            return
        visiting.append(path)
        visiting_set.add(path)
        for successor in outgoing.get(path, set()):
            visit(successor)
        visiting.pop()
        visiting_set.remove(path)
        visited.add(path)

    for path in outgoing:
        visit(path)
    return cycles


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))
