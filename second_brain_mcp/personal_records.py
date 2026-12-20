"""Private personal records. Atomic, immutable revisions in the backed-up task database."""

import json
import re
from datetime import UTC, date, datetime
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import task_store
from .personal_contracts import RECORD
from .schema_validation import SchemaValidationError, validate_schema
from .triage_evidence import sensitive_text

TABLE = """
    CREATE TABLE IF NOT EXISTS personal_events (
        operation_digest TEXT PRIMARY KEY NOT NULL, request_digest TEXT NOT NULL,
        record_id TEXT NOT NULL, version INTEGER NOT NULL CHECK(version>0),
        effective_date TEXT NOT NULL, payload TEXT NOT NULL, kind TEXT NOT NULL,
        scope TEXT NOT NULL, identity_digest TEXT NOT NULL,
        UNIQUE(record_id, version)
    )
"""
INVALID = "invalid fields for record kind or action. Check the tool description and use only relevant fields"
MISSING = "create requires kind and name. Changes require record_id and expected_version from list_records"
DATE_ERROR = (
    "use real YYYY-MM-DD dates. End dates must follow the start. Check the original record date"
)
UNSAFE = "record fields must be trimmed, single-line, non-sensitive text. Use http(s) links without credentials"
DUPLICATE = "matching active record exists. Check list_records and edit the exact record instead"
STALE = "stale_record. Check list_records with history=true and confirm the exact ID, scope and latest version"
CONFLICT = "operation_id already used with different arguments. Check existing state"
REQUIRED = "record needs collection for item, number/unit/date for measurement, project scope for checkpoint, or value for other kinds"
CREATE_HELP = {
    kind: f"No record saved. For {kind} use action=create, operation_id, kind, name and {fields}."
    for kind, fields in {
        "decision": "value (the choice). Use scope for the project, reason and alternatives (array), omit collection",
        "checkpoint": "a project scope and value (progress). Optional blocker, next_step and link",
        "reminder": "value (message). Use name for topic, repeat=true only for every match",
        "fact": "value (current fact). Optional aliases and link",
        "measurement": "number, unit and date (YYYY-MM-DD)",
        "item": "collection. Use note for details, item_status for state and rating from 0 to 5",
        "event": "event_date, optional event_status and preparation",
        "situation": "situation, state, value and any required waiting_for or blocker",
        "inventory": "inventory_type asset, consumable or subscription. For stock include quantity and unit",
        "incident": "symptoms, optional fix, verification, root_cause and failed_attempts",
    }.items()
}
INACTIVE = "record is archived or already active. Use restore only on archived records"
CUE_DATE = (
    "a reminder start date is fixed. Use snooze_until to defer or create a separate future reminder"
)
CONDITION_ERROR = (
    "for after_event use condition with only type and the confirmed or tentative event's "
    "record_id in the same scope. For no_reply give "
    "a source and check_after with offset. Only record verified checks after the deadline"
)
EVENT_ERROR = (
    "use event_date, optional end_date on or after it, and an IANA timezone with event_time"
)
STATE_ERROR = (
    "use situation, value, state and waiting_for only when waiting or blocker when blocked"
)
STOCK_ERROR = (
    "check inventory type, unit, dates and stock. For consume use positive quantity, omit amount "
    "and currency. For purchase use positive quantity and optional total amount with currency. "
    "Supply record_id, expected_version and operation_id. Omit other unchanged fields"
)
LINK_ERROR = "use tracks with current id and version of a nonrecurring open task or pending event in the same scope"
CORRECTION_ERROR = (
    "check exact previous value, source hash, owner and scope before correcting a fact"
)
PUBLIC_ERRORS = frozenset(
    {
        INVALID,
        MISSING,
        DATE_ERROR,
        UNSAFE,
        DUPLICATE,
        STALE,
        CONFLICT,
        REQUIRED,
        INACTIVE,
        CUE_DATE,
        CONDITION_ERROR,
        EVENT_ERROR,
        STATE_ERROR,
        STOCK_ERROR,
        LINK_ERROR,
        CORRECTION_ERROR,
        *CREATE_HELP.values(),
    }
)
KINDS = {
    "item": {"link", "collection", "item_status", "rating", "tags", "attributes"},
    "measurement": {"number", "unit"},
    "reminder": {
        "value",
        "aliases",
        "repeat",
        "expires",
        "snooze_until",
        "condition",
        "observation",
    },
    "decision": {"value", "reason", "alternatives", "link"},
    "fact": {"value", "aliases", "link", "replaces", "correction_source"},
    "inventory": {
        "inventory_type",
        "quantity",
        "unit",
        "reorder_at",
        "purchased_on",
        "merchant",
        "amount",
        "currency",
        "warranty_until",
        "renewal_date",
        "aliases",
        "link",
    },
    "incident": {
        "symptoms",
        "environment",
        "root_cause",
        "failed_attempts",
        "fix",
        "verification",
        "aliases",
        "link",
    },
    "checkpoint": {"value", "blocker", "next_step", "link", "stage"},
    "event": {
        "event_date",
        "end_date",
        "event_status",
        "event_time",
        "timezone",
        "preparation",
        "situation",
        "link",
    },
    "situation": {
        "situation",
        "value",
        "state",
        "waiting_for",
        "blocker",
        "next_step",
        "link",
        "tracks",
        "aliases",
    },
}
COMMON = {"name", "date", "note"}


def normalized(text):
    return " ".join(text.casefold().split())


def day():
    return datetime.now(UTC).date().isoformat()


def valid_date(value):
    try:
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except ValueError:
        raise ValueError(DATE_ERROR) from None


def check_text(value):
    if isinstance(value, dict):
        for item in value.values():
            check_text(item)
    elif isinstance(value, list):
        for item in value:
            check_text(item)
    elif isinstance(value, str):
        if value.strip() != value or not value.isprintable() or sensitive_text(value):
            raise ValueError(UNSAFE)
        if "://" in value:
            decoded = unquote(value)
            if (
                sensitive_text(decoded)
                or re.search(r"://[^/\s?#]*@", decoded)
                or re.search(
                    r"[?&#](?:[\w-]*(?:secret|signature|token)|key|sig|auth|credential)=",
                    decoded,
                    re.IGNORECASE,
                )
            ):
                raise ValueError(UNSAFE)


def decode(row):
    try:
        item = json.loads(row["payload"])
        validate_schema(item, RECORD)
        if (item["record_id"], item["version"], item["date"]) != (
            row["record_id"],
            row["version"],
            row["effective_date"],
        ):
            raise ValueError
        if (item["kind"], item["scope"], _key(item)) != (
            row["kind"],
            row["scope"],
            row["identity_digest"],
        ):
            raise ValueError
        return item
    except (ValueError, KeyError, TypeError, OverflowError, SchemaValidationError) as exc:
        raise task_store.TaskStoreUnavailable from exc


def events(db, *, history=False, as_of="", record_id="", kinds=(), scope="", collection_match=None):
    if (
        db is None
        or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='personal_events'"
        ).fetchone()
    ):
        return
    label = ", json_extract(payload,'$.collection') AS label" if collection_match else ""
    sql = f"SELECT *{label} FROM personal_events AS e WHERE effective_date<=?"
    args = [as_of or "9999-12-31"]
    if record_id:
        sql += " AND e.record_id=?"
        args.append(record_id)
    if kinds:
        sql += " AND e.kind IN (" + ",".join("?" for _ in kinds) + ")"
        args.extend(kinds)
    if scope:
        sql += " AND e.scope=?"
        args.append(scope)
    if not history:
        sql += " AND NOT EXISTS(SELECT 1 FROM personal_events n WHERE n.record_id=e.record_id AND n.version>e.version AND n.effective_date<=?)"
        args.append(args[0])
    for row in db.execute(sql, args):
        if collection_match and not collection_match(row["label"]):
            continue
        yield decode(row)


def _validate(item):
    kind = item["kind"]
    valid = KINDS[kind] | COMMON
    if kind == "inventory":
        valid.add("movement")
    if (
        item.keys()
        - valid
        - {"kind", "record_id", "updated_at", "status", "scope", "action", "version"}
    ):
        raise ValueError(INVALID)
    if kind == "item":
        if not item.get("collection"):
            raise ValueError(REQUIRED)
        attrs = item.get("attributes", [])
        if len({normalized(a["key"]) for a in attrs}) != len(attrs):
            raise ValueError(INVALID)
    elif kind == "measurement":
        if not {"unit", "number", "date"} <= item.keys():
            raise ValueError(REQUIRED)
    elif kind == "inventory":
        from .inventory import validate

        validate(item)
    elif kind == "incident":
        if not item.get("symptoms") or (item.get("verification") and not item.get("fix")):
            raise ValueError(REQUIRED)
    elif kind == "event":
        start = item.get("event_date")
        if (
            not start
            or item.get("end_date", start) < start
            or ("event_time" in item and "timezone" not in item)
        ):
            raise ValueError(EVENT_ERROR)
        if "timezone" in item:
            try:
                ZoneInfo(item["timezone"])
            except (ValueError, ZoneInfoNotFoundError):
                raise ValueError(EVENT_ERROR) from None
    elif kind == "situation":
        state = item.get("state")
        if (
            not state
            or not item.get("situation")
            or not item.get("value")
            or bool(item.get("waiting_for")) != (state == "waiting")
            or bool(item.get("blocker")) != (state == "blocked")
            or state in {"done", "cancelled"}
            and item.get("next_step")
        ):
            raise ValueError(STATE_ERROR)
    elif not item.get("value") or (kind == "checkpoint" and item["scope"] == "global"):
        raise ValueError(REQUIRED)
    if link := item.get("link"):
        try:
            parsed = urlsplit(link)
            if (
                parsed.scheme not in ("http", "https")
                or not parsed.hostname
                or parsed.username is not None
                or parsed.port == 0
                or parsed.netloc.endswith(":")
                or "\\" in link
                or " " in link
            ):
                raise ValueError
        except ValueError:
            raise ValueError(UNSAFE) from None
    if item.get("expires") and item["expires"] <= max(item["date"], item.get("snooze_until", "")):
        raise ValueError(DATE_ERROR)
    if item.get("snooze_until") and item["snooze_until"] < item["date"]:
        raise ValueError(DATE_ERROR)
    for label in ("date", "expires", "snooze_until", "event_date", "end_date"):
        if item.get(label):
            valid_date(item[label])


def _key(item):
    key = (
        item["scope"],
        item["kind"],
        normalized(item["name"]),
        normalized(item.get("collection", "")),
    )
    if item["kind"] == "measurement":
        key = (*key, item["date"], item["unit"], float(item["number"] or 0), item.get("note", ""))
    elif item["kind"] == "reminder":
        key = (*key, normalized(item["value"]))
        if "condition" in item:
            key = (*key, item["condition"])
    elif item["kind"] == "event":
        key = (
            *key,
            normalized(item.get("situation", "")),
            item["event_date"],
            item.get("event_time", ""),
        )
    elif item["kind"] == "situation":
        key = (*key, normalized(item["situation"]))
    elif item["kind"] == "incident":
        key = (*key, normalized(item.get("environment", "")))
    return task_store.digest(*key)


def checkpoint_number(name, scope):
    """Accept only an entire PR label, optionally prefixed by the exact scope."""
    label = normalized(name).removeprefix(normalized(scope) + " ")
    ref = re.fullmatch(r"(?:(?:pr|pull request)\s*#?\s*|#)([0-9]{1,12})", label)
    return ref[1] if ref else ""


def _duplicate(db, item):
    """A new revision applies from its effective day to infinity.

    Check only revisions with the same identity. At the first day of their
    intersection, a later edit of that record may have ended the overlap.
    """
    number = item["kind"] == "checkpoint" and checkpoint_number(item["name"], item["scope"])
    # Preserve immutable historical identity digests. Check equivalent labels in this scope.
    where = "kind='checkpoint' AND scope=?" if number else "identity_digest=?"
    sql = f"""
        SELECT * FROM personal_events e WHERE {where} AND record_id!=?
        AND NOT EXISTS (SELECT 1 FROM personal_events n WHERE n.record_id=e.record_id
            AND n.version>e.version AND n.effective_date<=max(?,e.effective_date))
    """
    args = (item["scope"] if number else _key(item), item["record_id"], item["date"])
    for row in db.execute(sql, args):
        existing = decode(row)
        if existing["status"] == "active" and (
            not number or checkpoint_number(existing["name"], item["scope"]) == number
        ):
            return True
    return False


def _change(item, action, fields):
    if (item["status"] == "archived") != (action == "restore"):
        raise ValueError(INACTIVE)
    if item["kind"] == "inventory":
        from .inventory import prepare_change

        if prepare_change(item, action, fields):
            return
    if action in {"purchase", "consume"}:
        raise ValueError(INVALID)
    if action == "record_check":
        if set(fields) != {"observation"} or item.get("condition", {}).get("type") != "no_reply":
            raise ValueError(CONDITION_ERROR)
        from .conditions import record_check

        record_check(item, fields["observation"])
        return
    if action == "edit":
        if not fields or not (fields.keys() <= KINDS[item["kind"]] | COMMON):
            raise ValueError(INVALID)
        if all(item.get(k) == v for k, v in fields.items()):
            raise ValueError(INVALID)
        if {"condition", "observation", "situation"} & fields.keys():
            raise ValueError(INVALID)
        if item["kind"] == "fact" and fields.get("value", item["value"]) != item["value"]:
            if "replaces" in fields and normalized(fields["replaces"]) != normalized(item["value"]):
                raise ValueError(CORRECTION_ERROR)
            for key in ("correction_source", "replaces", "note", "link"):
                item.pop(key, None)
        if item["kind"] == "incident" and any(
            k in fields and fields[k] != item.get(k)
            for k in ("fix", "environment", "symptoms", "root_cause")
        ):
            item.pop("verification", None)
        if item["kind"] == "situation" and "tracks" not in fields:
            item.pop("tracks", None)
        if item["kind"] == "reminder" and fields.get("date", item["date"]) != item["date"]:
            raise ValueError(CUE_DATE)
        if item["kind"] == "decision" and fields.get("value", item["value"]) != item["value"]:
            for k in ("reason", "alternatives", "note", "link"):
                item.pop(k, None)
        if any(k in fields and fields[k] != item.get(k) for k in ("state", "stage")):
            for k in ("waiting_for", "blocker", "next_step"):
                item.pop(k, None)
        if (
            item["kind"]
            in ("decision", "fact", "checkpoint", "event", "situation", "inventory", "incident")
            and "date" not in fields
        ):
            fields["date"] = max(day(), item["date"])
        if item["kind"] != "measurement" and fields.get("date", item["date"]) < item["date"]:
            raise ValueError(DATE_ERROR)
        item.update(fields)
        return
    if action in {"snooze", "dismiss", "acknowledge"} and item["kind"] != "reminder":
        raise ValueError(INVALID)
    if action == "snooze":
        if set(fields) != {"snooze_until"} or not fields["snooze_until"]:
            raise ValueError(INVALID)
        item.update(fields)
        return
    if fields:
        raise ValueError(INVALID)
    if action == "restore":
        item["status"] = "active"
        item.pop("observation", None)
    elif action != "acknowledge" or not item.get("repeat"):
        item["status"] = "archived"
    if item["kind"] == "situation":
        item.pop("tracks", None)
    if item["kind"] in {
        "decision",
        "fact",
        "checkpoint",
        "event",
        "situation",
        "inventory",
        "incident",
    }:
        item["date"] = max(day(), item["date"])


def manage_record(vault, *, operation_id, action, **fields):
    from .record_writes import manage_record as write

    return write(vault, operation_id=operation_id, action=action, **fields)
