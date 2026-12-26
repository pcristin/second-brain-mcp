"""Narrow task transitions with source and revision checks, never page writes."""

from datetime import date

from . import task_schedule, task_store
from .commitments import action_label, active_notes, task_items
from .project_writes import check_locked, check_stored_scope
from .triage_evidence import sensitive_text

INVALID_FIELDS = "use create with text or supply task_id and expected_version from list_commitments"
INVALID_TRANSITION = (
    "for complete, cancel or reopen omit text, list_name, due and scope. "
    "Copy task_id, version as expected_version and any read_page from list_commitments"
)
ATTACHED_SCOPE = "scope conflicts with the note. Check read_page and use the note's exact scope"
TASK_SCOPE = (
    "scope conflicts with the task. Check list_commitments and confirm the intended task and scope"
)
INVALID_EDIT = "edit requires a change to text, due, waiting_for or recurrence. Use empty due to clear a deadline"
INVALID_TEXT = "task fields must be nonblank, trimmed, single-line and free of sensitive material"
INVALID_BASIS = "verified_completion is only for complete. Other changes require a user request"
INVALID_DUE = "due must be a valid YYYY-MM-DD calendar date or an empty string"
STALE_SOURCE = (
    "stale_source. Check the active owner note with read_page and refresh list_commitments"
)
STALE_TASK = "stale_task. Refresh list_commitments with status all before making another change"
CONFLICT = "operation_id already used with different arguments. Review current state before a new operation"
CLOSED = "only open tasks can change. Use reopen on a completed or cancelled task first"
IMMUTABLE = "note wording is protected. Only task status and due may change"
TRACK_ONLY = (
    "use track only on a suggested item at the user's request. Review list_commitments first"
)
DUPLICATE = "duplicate open task. Check list_commitments and update the existing task instead"
SUGGESTED = (
    "matching note item. Use list_commitments with status suggested and track the confirmed item"
)
PUBLIC_ERRORS = frozenset(
    {
        *task_schedule.PUBLIC_ERRORS,
        INVALID_FIELDS,
        INVALID_TRANSITION,
        INVALID_EDIT,
        INVALID_TEXT,
        INVALID_BASIS,
        INVALID_DUE,
        STALE_SOURCE,
        STALE_TASK,
        CONFLICT,
        CLOSED,
        IMMUTABLE,
        ATTACHED_SCOPE,
        TASK_SCOPE,
        TRACK_ONLY,
        DUPLICATE,
        SUGGESTED,
    }
)


def _validate(action, operation_id, basis, fields):
    if basis == "verified_completion" and action != "complete":
        raise ValueError(INVALID_BASIS)
    if action == "create":
        if (
            "text" not in fields
            or fields.keys()
            - {"text", "scope", "list_name", "due", "read_page"}
            - task_schedule.OPTIONS
        ):
            raise ValueError(INVALID_FIELDS)
    else:
        required = {"task_id", "expected_version"}
        if not required <= fields.keys():
            raise ValueError(INVALID_FIELDS)
        # Scope and source are checked against the live target in _next_state.
        changes = fields.keys() - required - {"read_page", "scope"}
        if action == "track":
            if "read_page" not in fields or changes - {"due", "list_name"} - task_schedule.OPTIONS:
                raise ValueError(TRACK_ONLY)
        elif action == "edit":
            if not changes or changes - {"text", "due"} - task_schedule.OPTIONS:
                raise ValueError(INVALID_EDIT)
        elif changes:
            raise ValueError(INVALID_TRANSITION)
    for value in [
        operation_id,
        *(fields[k] for k in ("text", "list_name", "scope") if k in fields),
    ]:
        if not value or value != value.strip() or not value.isprintable() or sensitive_text(value):
            raise ValueError(INVALID_TEXT)
    if due := fields.get("due"):
        try:
            if date.fromisoformat(due).isoformat() != due:
                raise ValueError
        except ValueError:
            raise ValueError(INVALID_DUE) from None


def _current(db, task_id, note, expected_version):
    state = task_store.latest(db, task_id).get(task_id)
    key = note["key"] if note else ""
    if state is None or state["origin"] == "note":
        task = (
            next((t for t in note["found"] if t.get("task_id") == task_id), None) if note else None
        )
        if not task:
            raise ValueError(STALE_TASK)
        if state is None:
            state = {
                "task_id": task_id,
                "version": 0,
                "status": task["status"],
                "origin": "note",
                "source_key": key,
                "scope": "",
                "list_name": "",
                "text": None,
                "due": None,
            }
    if state["source_key"] != key:
        raise ValueError(STALE_SOURCE)
    if state["version"] != expected_version:
        raise ValueError(STALE_TASK)
    return state


def _next_state(db, op, action, fields, notes):
    note = None
    if ref := fields.get("read_page"):
        note = notes.get(ref["path"])
        if not note or not note["manageable"] or note["read_page"] != ref:
            raise ValueError(STALE_SOURCE)
        if "scope" in fields and fields["scope"] != note["scope"]:
            raise ValueError(ATTACHED_SCOPE)
    if action == "create":
        return {
            "task_id": task_store.digest("created", op),
            "status": "open",
            "version": 0,
            "origin": "attached" if note else "standalone",
            "source_key": note["key"] if note else "",
            "scope": "" if note else fields.get("scope", "global"),
            "list_name": fields.get("list_name", ""),
            "text": fields["text"],
            "due": fields.get("due", ""),
        }
    state = _current(db, fields["task_id"], note, fields["expected_version"])
    check_stored_scope(state["scope"])
    if not note and "scope" in fields and fields["scope"] != state["scope"]:
        raise ValueError(TASK_SCOPE)
    if action == "track":
        if state["status"] != "suggested":
            raise ValueError(TRACK_ONLY)
        state.update(status="open", list_name=fields.get("list_name", ""), due=fields.get("due"))
        return state
    if state["status"] == "suggested":
        raise ValueError(TRACK_ONLY)
    if action == "reopen" and state["status"] == "open":
        raise ValueError(CLOSED)
    if action != "reopen" and state["status"] != "open":
        raise ValueError(CLOSED)
    if action == "edit":
        if state["origin"] == "note" and "text" in fields:
            raise ValueError(IMMUTABLE)
        changes = {k: fields[k] for k in ("text", "due") if k in fields}
        schedule = state.get("schedule", {})
        if all(state[k] == value for k, value in changes.items()) and all(
            schedule.get(k, "" if k == "waiting_for" else {"unit": "none"}) == fields[k]
            for k in task_schedule.OPTIONS & fields.keys()
        ):
            raise ValueError(INVALID_EDIT)
        state.update(changes)
    else:
        state["status"] = {"complete": "done", "cancel": "cancelled", "reopen": "open"}[action]
    return state


def _check_duplicate(db, state, notes, ref):
    """Check inside the transaction so distinct agent requests cannot race."""
    note = notes[ref["path"]] if ref else None
    text = state["text"]
    if state["origin"] == "note":
        text = next(t["text"] for t in note["found"] if t.get("task_id") == state["task_id"])
    key = action_label(text)
    scope = note["scope"] if note else state["scope"]
    for item in task_items({ref["path"]: note} if note else {}, task_store.latest(db)):
        if (
            item.get("task_id") == state["task_id"]
            or item["scope"] != scope
            or item.get("read_page") != ref
            or action_label(item["text"]) != key
        ):
            continue
        if item["status"] == "suggested" and item.get("task_id") and state["origin"] == "attached":
            raise ValueError(SUGGESTED)
        if item["status"] == "open" and (
            item["list_name"] == state["list_name"] or item["origin"] == "note"
        ):
            raise ValueError(DUPLICATE)


def _receipt(db, row, *, replayed):
    latest = task_store.latest(db, row["task_id"]).get(row["task_id"])
    if not latest or latest["version"] < row["version"]:
        raise task_store.TaskStoreUnavailable
    older = row["version"] != latest["version"]
    if older and not replayed:
        raise task_store.TaskStoreUnavailable
    if not older and {"schedule": {}, **latest} != {"schedule": {}, **row}:
        raise task_store.TaskStoreUnavailable
    return {
        "latest_version": latest["version"],
        **task_schedule.public(row),
        **({"due": row["due"]} if row["due"] is not None else {}),
        "task_id": row["task_id"],
        "verify_with_list_commitments": {"task_id": row["task_id"], "status": "all"},
        "version": row["version"],
        "status": row["status"],
        "updated_at": row["updated_at"],
        "replayed": replayed,
        "scheduling": "not_performed",
        "delivery": "unconfirmed",
        "notice": (
            "Historical receipt. A newer revision exists. "
            if older
            else "Occurrence completed. Next due date is open. "
            if row.get("schedule", {}).get("completed_due")
            else ""
        )
        + "Now call list_commitments with verify_with_list_commitments to check the version. "
        "Source notes and scheduled notifications are unchanged.",
    }


def manage_task(vault, *, action, operation_id, basis, **fields):
    """Read the note under a shared source lock before serializing the task transaction."""
    vault._require_write()
    _validate(action, operation_id, basis, fields)
    op = task_store.digest(operation_id)
    request = task_store.digest(action, basis, fields)
    with vault._wiki_source_read_lock():
        check_locked(vault.root)
        notes = active_notes(vault.root)[0] if "read_page" in fields else {}
        with vault._mutation_lock(), task_store.connection(vault.root, write=True) as db:
            prior = task_store.previous(db, op)
            if prior:
                if prior["request_digest"] != request:
                    raise ValueError(CONFLICT)
                check_stored_scope(prior["scope"])
                from .situation_links import replay

                return replay(
                    db,
                    _receipt(db, prior, replayed=True),
                    "task",
                    prior["task_id"],
                    prior["version"],
                )
            state = _next_state(db, op, action, fields, notes)
            if state["due"] is None and fields.get("recurrence", {}).get("unit") not in (
                None,
                "none",
            ):
                source = notes[fields["read_page"]["path"]]
                state["due"] = next(
                    t["due"] for t in source["found"] if t.get("task_id") == state["task_id"]
                )
            task_schedule.apply(state, action, fields)
            if action in {"create", "track", "reopen"} or "text" in fields:
                _check_duplicate(db, state, notes, fields.get("read_page"))
            row = task_store.append(db, op, request, action, basis, state)
            receipt = _receipt(db, row, replayed=False)
            if action != "create":
                from .situation_links import sync

                scope = row["scope"] or notes[fields["read_page"]["path"]]["scope"]
                sync(
                    db,
                    receipt,
                    root=vault.root,
                    kind="task",
                    source_id=row["task_id"],
                    scope=scope,
                    version=row["version"],
                    completed=row["status"] == "done",
                    detach="text" in fields or bool(row.get("schedule", {}).get("recurrence")),
                )
            return receipt
