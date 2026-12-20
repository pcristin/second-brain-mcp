"""Resolve the current owner's notes and combine them with private task revisions."""

import hashlib
import re
from datetime import UTC, date, datetime

from . import task_schedule, task_store
from .frontmatter import parse_frontmatter, strip_frontmatter
from .task_policy import HINT_GUIDANCE, MAX_TASK_PAGE, SUGGESTION_GUIDANCE, note_status
from .temporal_selection import (
    frontmatter_path_list,
    parse_temporal_timestamp,
    select_current,
)
from .triage_evidence import safe_evidence_path, sensitive_text
from .trust_policy import trust_zone_for_path

_OPEN = re.compile(
    r"^(?:[-*+] +)?(?:\[ \] +|(?:todo|next action|задача|сделать):\s*|"
    r"i (?:still need|need|have|promised|agreed) to |remind me to |"
    r"мне (?:нужно|надо) |я (?:обещал[аи]?|должен|должна) |напомни мне )(.+)$",
    re.IGNORECASE,
)
_CHECKED = re.compile(r"^(?:[-*+] +)?\[[xX]\] +(.+)$")
_CHECKBOX = re.compile(r"^(?:[-*+] +)?\[ \] +(.+)$")
_UNCERTAIN = re.compile(
    r"\b(?:done|finished|complete[d]?|closed|cancell?ed|no longer|never|not|don't|if|unless|"
    r"example|sample|maybe|не|уже|закрыто|сделано|отмен\w*|выполнено|если|пример)\b",
    re.IGNORECASE,
)
_DATE = re.compile(r"(?<!\w)\d{4}-\d{2}-\d{2}(?!\d)")
_DUE = re.compile(
    r"(?:^|\b)(?:due(?: by| on)?|by|on|deadline|до|к|срок|на)\s*:?\s*$", re.IGNORECASE
)
_NOTICE = (
    "Check any cited source. Task status and due here take precedence over the original wording. "
    f"{SUGGESTION_GUIDANCE} A deadline is not an alert time. "
    "Schedule only on an explicit user request via a separate scheduler. Confirm the scheduler receipt "
    "and distinguish scheduling from delivery."
)
_RECEIPT = {"scheduling": "not_performed", "delivery": "unconfirmed", "notice": _NOTICE}


def _due(line):
    dates = list(_DATE.finditer(line))
    if len(dates) != 1 or not _DUE.search(line[: dates[0].start()]):
        return ""
    try:
        return date.fromisoformat(dates[0][0]).isoformat()
    except ValueError:
        return ""


def extract(text, *, checkboxes_only=False):
    """Prefer explicit tasks to inferred promises. Ignore quoted and fenced examples."""
    pending, closed = {}, set()
    fence = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith(("~~~", chr(96) * 3)):
            if not fence:
                fence = line[:3]
            elif line.startswith(fence):
                fence = None
            continue
        if fence or raw.startswith(("    ", "\t")) or line.endswith("?") or len(line) > 360:
            continue
        checked = _CHECKED.match(line)
        if checked:
            closed.add(checked[1].strip().casefold())
            continue
        match = (_CHECKBOX if checkboxes_only else _OPEN).match(line)
        if not match or _UNCERTAIN.search(line) or sensitive_text(line):
            continue
        key = match[1].strip().casefold()
        if key:
            pending[key] = {
                "text": line,
                "due": _due(line),
                "unique": key not in pending,
            }
    return [task for key, task in pending.items() if key not in closed]


def _eligible(metadata):
    return (
        metadata.get("privacy", "personal") in {"personal", "public"}
        and metadata.get("speaker_role", "owner") == "owner"
        and metadata.get("status", "active") == "active"
        and not metadata.get("retracted_at")
        and not any(
            metadata.get(k) not in (None, "", [], "[]")
            for k in (
                "source_uri",
                "source_ref",
                "source_uris",
                "source_paths",
            )
        )
        and metadata.get("trust_zone", "canonical") in {"canonical", "protected", "reviewed"}
        and str(metadata.get("review_required", "")).lower() not in {"true", "1", "yes"}
    )


def _owner_goal(path, meta):
    """Only explicit owner checkboxes can survive a goal's supporting citations."""
    return (
        path.startswith("wiki/goals/")
        and meta.get("type") == "goal"
        and meta.get("speaker_role") == "owner"
        and meta.get("trust_zone") == "protected"
    )


def with_hint(receipt, args):
    """Annotate a confirmed write without promoting its content or implying delivery."""
    if not isinstance(receipt, dict) or not _eligible(args) or receipt.get("duplicate_of"):
        return receipt
    commit = receipt.get("commit")
    recording = receipt.get("recording")
    saved = receipt.get("path") and isinstance(commit, dict) and commit.get("committed") is True
    recorded = isinstance(recording, dict) and recording.get("status") in {
        "complete",
        "retained_durable",
    }
    if not (saved or recorded) or receipt.get("privacy") == "sensitive":
        return receipt
    cited = bool(args.get("sources"))
    if cited:
        # Only curated save_memory writes have a goal path and these defaults.
        # Attributed captures with source references remain excluded.
        meta = {
            "type": args.get("page_type"),
            "speaker_role": args.get("speaker_role", "owner"),
            "trust_zone": args.get("trust_zone") or "protected",
        }
        if not saved or recording or not _owner_goal(receipt["path"], meta):
            return receipt
    tasks = extract(args.get("content", ""), checkboxes_only=cited)
    if not tasks:
        return receipt
    dates = sorted({t["due"] for t in tasks if t["due"]})
    return {
        **receipt,
        "commitment_hint": {
            **_RECEIPT,
            "notice": HINT_GUIDANCE + " No alerts were scheduled or delivered.",
            "candidates": len(tasks),
            "due_dates": dates[:10],
        },
    }


def _inventory(root, scope, documents=None):
    pages, tasks = [], {}
    partial = False
    for path in sorted((root / "wiki").rglob("*.md")):
        rel = path.relative_to(root).as_posix()
        if path.name == "index.md" or rel == "wiki/log.md" or rel.startswith("wiki/sources/"):
            continue
        try:
            page = safe_evidence_path(root, rel)
            if not page.is_file() or page.stat().st_size > 1_048_576:
                partial = True
                continue
            raw = page.read_bytes()
            text = raw.decode("utf-8")
            meta = parse_frontmatter(text)
            if not meta or meta.get("retracted_at"):
                continue
            domain = meta.get("scope") or "global"
            zone = str(trust_zone_for_path(rel, meta))
            if (scope and scope != domain) or zone not in {
                "canonical",
                "protected",
                "reviewed",
            }:
                continue
            record = {
                "path": rel,
                "scope": domain,
                "trust_zone": zone,
                "status": meta.get("status", "active"),
            }
            for k in ("valid_from", "valid_until"):
                parse_temporal_timestamp(meta.get(k), field=k)
                record[k] = meta.get(k)
            normalized = text.replace("\r\n", "\n")
            for k in ("supersedes", "superseded_by"):
                record[k] = frontmatter_path_list(normalized, k)
            pages.append(record)
            if (
                not _eligible(dict(meta, status="active") if documents is not None else meta)
                or sensitive_text(text)
                or any(
                    frontmatter_path_list(normalized, k)
                    for k in ("source_paths", "source_uris", "source_ref", "source_uri")
                )
            ):
                continue
            if (
                documents is not None
                and record["status"]
                in {
                    "active",
                    "done",
                    "blocked",
                    "paused",
                    "archived",
                    "superseded",
                }
                and (
                    zone != "protected"
                    and meta.get("type") not in ("person", "goal")
                    and not rel.startswith("wiki/people/")
                )
            ):
                documents[rel] = {
                    "path": rel,
                    "scope": domain,
                    "metadata": meta,
                    "text": strip_frontmatter(text),
                    "title": meta.get("title", path.stem),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
            if record["status"] != "active":
                continue
            cited = meta.get("sources") not in (None, "", "[]") or bool(
                frontmatter_path_list(normalized, "sources")
            )
            manageable = (
                meta.get("speaker_role") == "owner"
                and meta.get("type", "").casefold() != "person"
                and not rel.startswith("wiki/people/")
                and (
                    zone != "protected"
                    or (meta.get("type") == "goal" and (not cited or _owner_goal(rel, meta)))
                )
            )
            found = []
            if not cited or _owner_goal(rel, meta):
                found = extract(strip_frontmatter(text), checkboxes_only=cited)
            if found or manageable:
                key = task_store.source_key(rel, domain)
                for task in found:
                    if task.pop("unique") and manageable:
                        task["task_id"] = task_store.line_id(key, task["text"])
                    task["status"] = note_status(meta, "task_id" in task)
                tasks[rel] = {
                    "key": key,
                    "scope": domain,
                    "manageable": manageable,
                    "found": found,
                    "read_page": {
                        "path": rel,
                        "expected_content_sha256": hashlib.sha256(raw).hexdigest(),
                    },
                }
        except (OSError, ValueError, OverflowError):
            partial = True
    return pages, tasks, partial


def active_notes(root, scope="", *, documents=None):
    """Resolve eligibility identically for reads and writes under a wiki snapshot."""
    pages, notes, partial = _inventory(root, scope, documents)
    selected = select_current(pages, as_of=datetime.now(UTC).isoformat(), scope=scope)
    # Conflicting protected links cannot change authoritative temporal selection.
    # Withhold ambiguous tasks locally if both ends still appear current.
    current = {p["path"]: p for p in selected["current"]}
    ambiguous = set()
    for page in current.values():
        for link in page["supersedes"] + page["superseded_by"]:
            if link in current and current[link]["scope"] == page["scope"]:
                ambiguous.update((link, page["path"]))
                partial = True
    if documents is not None:
        states = {p["path"]: p["temporal_state"] for p in selected["historical"]}
        for path, doc in documents.items():
            doc["state"] = "ambiguous" if path in ambiguous else states.get(path, "current")
        from .corrections import superseded

        for path in superseded(root, documents):
            documents[path]["state"] = "corrected"
    return {p: notes[p] for p in current if p in notes and p not in ambiguous}, partial


def action_label(text):
    """Compare exact actions independent of list markers, capitalization and spacing."""
    match = _OPEN.match(text)
    return " ".join((match[1] if match else text).casefold().split())


def task_items(notes, revisions):
    parents = {}
    for note in notes.values():
        if note["manageable"]:
            parents[note["key"]] = note
        for task in note["found"]:
            item = dict(
                **task,
                scope=note["scope"],
                read_page=note["read_page"],
                origin="note",
                list_name="",
            )
            if "task_id" in task:
                row = revisions.get(task["task_id"])
                item["version"] = 0
                if row:
                    item.update(task_schedule.public(row))
                    item.update(
                        version=row["version"],
                        status=row["status"],
                        list_name=row["list_name"],
                        updated_at=row["updated_at"],
                    )
                    if row["due"] is not None:
                        item["due"] = row["due"]
            yield item
    for row in revisions.values():
        if row["origin"] == "note":
            continue
        item = {
            k: row[k]
            for k in (
                "task_id",
                "version",
                "status",
                "updated_at",
                "origin",
                "text",
                "due",
                "scope",
                "list_name",
            )
        }
        item.update(task_schedule.public(row))
        if row["origin"] == "attached":
            parent = parents.get(row["source_key"])
            if not parent:
                continue
            item.update(read_page=parent["read_page"], scope=parent["scope"])
        yield item


def timing(due, today=None):
    if not due:
        return "undated"
    if not today:
        return "dated"
    return "overdue" if due < today else "today" if due == today else "upcoming"


def list_commitments(
    vault,
    *,
    today=None,
    limit=10,
    offset=0,
    scope="",
    status="open",
    list_name="",
    path="",
    task_id="",
    query="",
    waiting_for="",
    waiting_only=False,
    recurring_only=False,
):
    """Use the supplied local date for comparisons. Never guess a caller's time zone."""
    try:
        if today is not None and today != date.fromisoformat(today).isoformat():
            raise ValueError
    except ValueError:
        raise ValueError("today must be a valid calendar date in YYYY-MM-DD format") from None
    if scope != scope.strip():
        raise ValueError("scope must be an exact string without surrounding whitespace")
    with vault._wiki_source_read_lock():
        notes, partial = active_notes(vault.root, scope)
        with task_store.connection(vault.root) as db:
            revisions = task_store.latest(db, task_id)
    items = []
    for item in task_items(notes, revisions):
        if (
            (status != "all" and item["status"] != status)
            or (scope and item["scope"] != scope)
            or (list_name and item["list_name"] != list_name)
            or (path and item.get("read_page", {}).get("path") != path)
            or (task_id and item.get("task_id") != task_id)
            or (
                query
                and not any(
                    query.casefold() in value.casefold()
                    for value in (item["text"], item["list_name"], item.get("waiting_for", ""))
                )
            )
            or (waiting_only and not item.get("waiting_for"))
            or (waiting_for and item.get("waiting_for", "").casefold() != waiting_for.casefold())
            or (recurring_only and not item.get("recurrence"))
        ):
            continue
        item["timing"] = timing(item["due"], today)
        items.append(item)
    items.sort(
        key=lambda x: (
            not x["due"],
            x["due"],
            x.get("read_page", {}).get("path", ""),
            x.get("task_id", "") if x["origin"] != "note" else "",
        )
    )
    page = items[offset : offset + min(limit, MAX_TASK_PAGE)]
    next_offset = offset + len(page)
    more = len(items) > next_offset
    notice = (
        "Tasks only. For stock or a count correction check inventory_status and list_records kind=inventory. "
        "For a delivery, booking or appointment also check list_records kind=event. "
        "A missing task says nothing about that event. " + _NOTICE
    )
    if not today:
        notice = (
            "Supply today as the user's local date (YYYY-MM-DD) to classify deadlines. " + notice
        )
    if limit > MAX_TASK_PAGE:
        notice = f"Page size capped at {MAX_TASK_PAGE}. " + notice
    if more:
        notice = (
            f"More matches available. Continue with offset={next_offset} and the same filters. "
            + notice
        )
    return {
        **_RECEIPT,
        "today": today or "",
        "notice": notice,
        "items": page,
        "has_more": more,
        "next_offset": next_offset,
        "partial": partial,
        "total": len(items),
    }
