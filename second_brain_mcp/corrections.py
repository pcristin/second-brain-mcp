"""Scoped owner corrections suppress stale evidence in current views only.

Source Markdown and historical revisions are never modified by this projection.
"""

import hashlib
import re
from collections import defaultdict
from pathlib import Path

from . import task_store
from .personal_records import CORRECTION_ERROR, day, events, normalized
from .triage_evidence import safe_evidence_path


def _pattern(value):
    return re.compile(r"(?<!\w)" + re.escape(normalized(value)) + r"(?!\w)")


def validate_correction(vault, item):
    from .commitments import active_notes

    old = item.get("replaces")
    if not old or normalized(old) == normalized(item["value"]):
        raise ValueError(CORRECTION_ERROR)
    if source := item.get("correction_source"):
        docs = {}
        active_notes(vault.root, item["scope"], documents=docs)
        d = docs.get(source["path"])
        if (
            not d
            or d["state"] != "current"
            or d["sha256"] != source["expected_content_sha256"]
            or not _pattern(old).search(normalized(d["title"] + " " + d["text"]))
        ):
            raise ValueError(CORRECTION_ERROR)


def _rules(root, scopes, as_of):
    if not isinstance(root, (str, Path)) or not scopes:
        return
    by_id = defaultdict(list)
    with task_store.connection(root) as db:
        for row in events(db, history=True, as_of=as_of or day(), kinds=("fact",)):
            if row["scope"] in scopes:
                by_id[row["record_id"]].append(row)
    for rows in by_id.values():
        current = max(rows, key=lambda r: r["version"])
        if current["status"] != "active":
            continue
        keep = normalized(current["value"])
        labels = {s for row in rows for s in [row["name"], *row.get("aliases", [])]}
        previous = {normalized(t) for row in rows for t in [row["value"], row.get("replaces", "")]} - {
            "",
            keep,
        }
        if previous:
            sources = {
                (r["correction_source"]["path"], r["correction_source"]["expected_content_sha256"])
                for r in rows
                if r.get("correction_source") and normalized(r["replaces"]) in previous
            }
            yield current["scope"], list(map(_pattern, labels)), list(map(_pattern, previous)), sources


def superseded(root, docs, as_of=""):
    rules = defaultdict(list)
    for scope, labels, values, sources in _rules(root, {d["scope"] for d in docs.values()}, as_of):
        rules[scope].append((labels, values, sources))
    if not rules:
        return set()
    blocked = set()
    for path, d in docs.items():
        if d["scope"] not in rules:
            continue
        body = normalized(d["title"] + " " + d.get("content", d.get("text", "")))
        digest = d.get("sha256")
        for labels, values, sources in rules[d["scope"]]:
            if not any(p.search(body) for p in values):
                continue
            if digest is None and any(p == path for p, _ in sources):
                try:
                    digest = hashlib.sha256(safe_evidence_path(root, path).read_bytes()).hexdigest()
                except (ValueError, OSError):
                    blocked.add(path)
                    break
            if (path, digest) in sources or any(p.search(body) for p in labels):
                blocked.add(path)
                break
    return blocked


def restrict(root, candidates, temporal, as_of):
    when = temporal["as_of"][:10] if as_of else day()
    blocked = superseded(root, temporal["candidates_by_path"], when)
    if not blocked:
        return candidates
    from .pr_identity import _selection_for_paths

    remaining = {p: c for p, c in candidates.items() if p not in blocked}
    _selection_for_paths(temporal["selection"], temporal["candidates_by_path"].keys() - blocked)
    return remaining
