"""Serialize private changes and their dependent situation transitions in a single transaction."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime

from . import task_store
from .personal_contracts import RECORD
from .personal_records import (
    CONDITION_ERROR,
    CONFLICT,
    CREATE_HELP,
    DUPLICATE,
    INVALID,
    MISSING,
    REQUIRED,
    STALE,
    TABLE,
    _change,
    _duplicate,
    _key,
    _validate,
    check_text,
    day,
    decode,
    events,
)
from .schema_validation import validate_schema
from .project_writes import check_locked, check_stored_scope


def _receipt(db, record, replayed):
    latest = next(events(db, record_id=record["record_id"]), None)
    if not latest or latest["version"] < record["version"]:
        raise task_store.TaskStoreUnavailable
    older = record["version"] != latest["version"]
    if (older and not replayed) or (not older and latest != record):
        raise task_store.TaskStoreUnavailable
    receipt = {
        "latest_version": latest["version"],
        "record": record,
        "replayed": replayed,
        "scheduling": "not_performed",
        "delivery": "unconfirmed",
        "verify_with_list_records": {"record_id": record["record_id"], "history": True, "limit": 1},
        "notice": (
            "Historical receipt. A newer revision exists. " if older else "Private revision stored. "
        )
        + "Now call list_records with verify_with_list_records and check the version. No alert scheduled or delivered.",
    }
    if (
        not replayed
        and record.get("event_status") == "done"
        and record["action"] == "edit"
        and record["date"] <= day()
    ):
        receipt["check_conditions"] = {"scope": record["scope"], "event_id": record["record_id"]}
        receipt["notice"] += (
            " After verification call check_conditions with the supplied arguments. "
            "Show only ready reminders, then acknowledge one-time ones and verify."
        )
    return receipt


@contextmanager
def _record_transaction(vault):
    with vault._wiki_source_read_lock(), vault._mutation_lock():
        check_locked(vault.root)
        with task_store.connection(vault.root, write=True) as db:
            yield db


def manage_record(vault, *, operation_id, action, **fields):
    vault._require_write()
    check_text([operation_id, fields])
    op = task_store.digest("personal", operation_id)
    request = task_store.digest(action, fields)
    with _record_transaction(vault) as db:
        db.execute(TABLE)
        db.execute(
            "CREATE INDEX IF NOT EXISTS personal_kind ON personal_events(kind,scope,effective_date)"
        )
        db.execute("CREATE INDEX IF NOT EXISTS personal_identity ON personal_events(identity_digest)")
        old = db.execute("SELECT * FROM personal_events WHERE operation_digest=?", (op,)).fetchone()
        if old:
            if old["request_digest"] != request:
                raise ValueError(CONFLICT)
            row = decode(old)
            check_stored_scope(row["scope"])
            receipt = _receipt(db, row, True)
            if row["kind"] == "event":
                from .situation_links import replay

                return replay(db, receipt, "event", row["record_id"], row["version"])
            return receipt
        if action == "create":
            if (
                not {"kind", "name"} <= fields.keys()
                or {"record_id", "expected_version"} & fields.keys()
            ):
                raise ValueError(MISSING)
            if fields["kind"] == "measurement" and "date" not in fields:
                raise ValueError(CREATE_HELP["measurement"])
            item = {
                "date": day(),
                "scope": "global",
                "version": 0,
                "status": "active",
                "record_id": task_store.digest("record", op),
                **fields,
            }
        else:
            record_id = fields.pop("record_id", None)
            version = fields.pop("expected_version", None)
            if not record_id or not version:
                raise ValueError(MISSING)
            item = next(events(db, record_id=record_id), None)
            if not item or item["version"] != version:
                raise ValueError(STALE)
            check_stored_scope(item["scope"])
            for k in ("kind", "scope"):
                if fields.pop(k, item[k]) != item[k]:
                    raise ValueError(STALE)
            old_name = item["name"]
            _change(item, action, fields)
        if action == "create":
            if item["kind"] == "event":
                item.setdefault("event_status", "tentative")
            if item.get("inventory_type") == "asset":
                item.setdefault("quantity", 1)
            if "observation" in item:
                raise ValueError(CONDITION_ERROR)
        item.update(
            action=action,
            updated_at=datetime.now(UTC).isoformat(timespec="microseconds"),
            version=item["version"] + 1,
        )
        try:
            _validate(item)
            if "tracks" in item:
                from .situation_links import validate

                validate(vault, db, item)
            if item["kind"] == "fact" and ("replaces" in fields or "correction_source" in fields):
                from .corrections import validate_correction

                validate_correction(vault, item)
            if "condition" in item:
                from .conditions import validate_condition

                validate_condition(db, item, action)
        except ValueError as exc:
            if action == "create" and str(exc) in (REQUIRED, INVALID):
                raise ValueError(CREATE_HELP[item["kind"]]) from None
            raise
        receipt = append_revision(db, op, request, item)
        if action != "create" and item["kind"] == "event":
            from .situation_links import sync

            sync(
                db,
                receipt,
                root=vault.root,
                kind="event",
                source_id=item["record_id"],
                scope=item["scope"],
                version=item["version"],
                completed=item["event_status"] == "done",
                detach=item["status"] != "active" or item["name"] != old_name or item["date"] > day(),
            )
        return receipt


def append_revision(db, op, request, item):
    _validate(item)
    if item["status"] == "active" and _duplicate(db, item):
        raise ValueError(DUPLICATE)
    validate_schema(item, RECORD)
    db.execute(
        "INSERT INTO personal_events VALUES (?,?,?,?,?,?,?,?,?)",
        (
            op,
            request,
            item["record_id"],
            item["version"],
            item["date"],
            json.dumps(item, allow_nan=False),
            item["kind"],
            item["scope"],
            _key(item),
        ),
    )
    return _receipt(db, item, False)
