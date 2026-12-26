"""Explicit dependency links only. Apply completion and undo inside the originating transaction."""

import re
from datetime import UTC, datetime

from . import task_store
from .commitments import active_notes, task_items
from .personal_records import LINK_ERROR, day, events, normalized


def validate(vault, db, record):
    link = record["tracks"]
    scope = record["scope"]
    if record["state"] in ("done", "cancelled") or record["date"] > day():
        raise ValueError(LINK_ERROR)
    if link["kind"] == "event":
        target = next(events(db, kinds=("event",), record_id=link["id"], scope=scope), None)
        if (
            not target
            or target["version"] != link["version"]
            or target["status"] != "active"
            or target["date"] > day()
            or target["event_status"] not in ("confirmed", "tentative")
        ):
            raise ValueError(LINK_ERROR)
    else:
        rows = task_store.latest(db, link["id"])
        notes = (
            {}
            if rows and rows[link["id"]]["origin"] == "standalone"
            else active_notes(vault.root, scope)[0]
        )
        if not any(
            t.get("task_id") == link["id"]
            and t["scope"] == scope
            and t["status"] == "open"
            and t["version"] == link["version"]
            and not t.get("recurrence")
            for t in task_items(notes, rows)
        ):
            raise ValueError(LINK_ERROR)
    count = sum(
        1
        for r in events(db, kinds=("situation",), scope=scope)
        if r["record_id"] != record["record_id"]
        and r["status"] == "active"
        and r.get("tracks", {}).get("id") == link["id"]
    )
    if count >= 20:
        raise ValueError(LINK_ERROR)


def _original(db, current):
    rows = events(db, record_id=current["record_id"], history=True)
    return max((r for r in rows if r["action"] != "sync"), key=lambda r: r["version"])


def sync(db, receipt, *, root, kind, source_id, scope, version, completed, detach=False):
    from .record_writes import append_revision
    from .project_writes import check_linked_record

    changed = []
    checked_scopes = set()
    # Materialize first. The loop appends new rows in the same table.
    for row in list(events(db, kinds=("situation",), scope=scope)):
        link = row.get("tracks", {})
        if (
            row["status"] != "active"
            or link.get("kind") != kind
            or link.get("id") != source_id
            or link["version"] != version - 1
            or row["date"] > day()
        ):
            continue
        # A denial rolls back the originating change and all dependent revisions.
        if row["scope"] not in checked_scopes:
            check_linked_record(root, row["scope"], kind)
            checked_scopes.add(row["scope"])
        new = dict(row)
        if completed and not detach:
            for key in ("blocker", "waiting_for", "next_step"):
                new.pop(key, None)
            new.update(state="done", value="Completed via linked " + kind)
        elif row["state"] == "done":
            old = _original(db, row)
            new = {**old, "version": row["version"]}
        if detach:
            new.pop("tracks", None)
        else:
            new["tracks"] = {**link, "version": version}
        new.update(
            date=day(),
            action="sync",
            version=row["version"] + 1,
            updated_at=datetime.now(UTC).isoformat(timespec="microseconds"),
        )
        op = task_store.digest("linked_situation", kind, source_id, version, row["record_id"])
        append_revision(db, op, task_store.digest(new), new)
        changed.append({"record_id": new["record_id"], "version": new["version"]})
    return _with_updates(receipt, changed)


def _with_updates(receipt, changed):
    if changed:
        receipt["situation_updates"] = sorted(changed, key=lambda r: r["record_id"])
        receipt["notice"] += (
            " Linked situations changed in the same transaction. Verify each version with list_records."
        )
    return receipt


def replay(db, receipt, kind, source_id, version):
    """Reconstruct the original linked revisions even after detach or subsequent edits."""
    # A protected checkbox can already be linked at version zero.
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='personal_events'"
    ).fetchone():
        return receipt
    rows = db.execute(
        "SELECT operation_digest, record_id, version FROM personal_events "
        "WHERE kind='situation' AND json_extract(payload,'$.action')='sync'"
    )
    changes = [
        {"record_id": i, "version": v}
        for op, i, v in rows
        if op == task_store.digest("linked_situation", kind, source_id, version, i)
    ]
    return _with_updates(receipt, changes)


def review_candidates(groups, docs):
    """Direct case AND component mention. Never use prose alone to set a state."""
    from .continuity import _evidence

    for row in groups["outstanding"] + groups["waiting"]:
        terms = [normalized(t) for t in [row["name"], *row.get("aliases", [])]]
        patterns = [re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w)") for term in terms]
        case = re.compile(r"(?<!\w)" + re.escape(normalized(row["situation"])) + r"(?!\w)")
        for doc in docs.values():
            if doc["state"] != "current" or doc["scope"] != row["scope"]:
                continue
            content = normalized(doc["title"] + " " + doc["text"])
            if not case.search(content) or not any(p.search(content) for p in patterns):
                continue
            source = _evidence(doc, "component", "")
            if source["date"][:10] >= row["date"]:
                groups["updates_to_review"].append(
                    {"record_id": row["record_id"], "version": row["version"], "source": source}
                )
    groups["updates_to_review"].sort(key=lambda r: r["source"]["date"], reverse=True)
