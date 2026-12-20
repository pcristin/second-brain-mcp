"""Optional fields on individual task revisions, including calendar-based recurrence."""

import calendar
import json
from datetime import date, timedelta

from .task_store import TaskStoreUnavailable
from .triage_evidence import sensitive_text

OPTIONS = {"recurrence", "waiting_for"}
INVALID_RULE = "recurrence requires a dated task and unit day, week, month or year with every 1 to 365"
INVALID_WAIT = (
    "waiting_for needs a short single-line name without secrets. Use empty text to stop waiting"
)
RANGE = "next recurrence is outside the supported calendar range"
PUBLIC_ERRORS = {INVALID_RULE, INVALID_WAIT, RANGE}


def persist(db, row):
    options = row.get("schedule")
    if not options:
        return
    db.execute("""
        CREATE TABLE IF NOT EXISTS task_schedule (
            task_id TEXT NOT NULL, version INTEGER NOT NULL, options TEXT NOT NULL,
            PRIMARY KEY(task_id,version)
        )
    """)
    db.execute(
        "INSERT INTO task_schedule VALUES (?,?,?)",
        (row["task_id"], row["version"], json.dumps(options, sort_keys=True)),
    )


def hydrate(db, rows):
    if (
        not rows
        or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_schedule'"
        ).fetchone()
    ):
        return
    for state in rows:
        row = db.execute(
            "SELECT options FROM task_schedule WHERE task_id=? AND version=?",
            (state["task_id"], state["version"]),
        ).fetchone()
        if row:
            try:
                state["schedule"] = json.loads(row[0])
                if not isinstance(state["schedule"], dict):
                    raise TaskStoreUnavailable
            except (ValueError, TypeError) as exc:
                raise TaskStoreUnavailable from exc


def public(row):
    schedule = row.get("schedule", {})
    return {k: schedule[k] for k in ("waiting_for", "recurrence", "completed_due") if k in schedule}


def _advance(due, rule, anchor):
    delta = rule["every"]
    unit = rule["unit"]
    try:
        if unit in ("day", "week"):
            return due + timedelta(days=delta * (7 if unit == "week" else 1))
        month = due.month - 1 + delta * (12 if unit == "year" else 1)
        year, month = due.year + month // 12, month % 12 + 1
        return date(year, month, min(anchor, calendar.monthrange(year, month)[1]))
    except (ValueError, OverflowError):
        raise ValueError(RANGE) from None


def apply(state, action, fields):
    """Preserve the original day through short months. Never skip unpaid occurrences."""
    options = dict(state.get("schedule", {}))
    options.pop("completed_due", None)
    if "waiting_for" in fields:
        name = fields["waiting_for"]
        if name:
            if name.strip() != name or not name.isprintable() or sensitive_text(name):
                raise ValueError(INVALID_WAIT)
            options["waiting_for"] = name
        else:
            options.pop("waiting_for", None)
    if "recurrence" in fields:
        rule = fields["recurrence"]
        if rule == {"unit": "none"}:
            options.pop("recurrence", None)
            options.pop("anchor", None)
        elif rule["unit"] == "none" or "every" not in rule:
            raise ValueError(INVALID_RULE)
        else:
            options["recurrence"] = rule
    if rule := options.get("recurrence"):
        if not state["due"]:
            raise ValueError(INVALID_RULE)
        due = date.fromisoformat(state["due"])
        if "due" in fields or "anchor" not in options:
            options["anchor"] = due.day
        if action == "complete":
            options["completed_due"] = state["due"]
            state["due"] = _advance(due, rule, options["anchor"]).isoformat()
            state["status"] = "open"
    state["schedule"] = options
