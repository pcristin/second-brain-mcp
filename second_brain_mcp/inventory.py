"""Inventory balances are current snapshots. Purchase history comes only from actual revisions."""

from decimal import Decimal

from . import task_store
from .agenda_dates import window
from .continuity import _sections
from .personal_records import (
    DATE_ERROR,
    STOCK_ERROR,
    check_text,
    day,
    events,
    normalized,
    valid_date,
)


def validate(item):
    kind = item.get("inventory_type")
    if not kind or item["date"] > day() or ("amount" in item) != ("currency" in item):
        raise ValueError(STOCK_ERROR)
    for label in ("warranty_until", "purchased_on", "renewal_date"):
        if label in item:
            valid_date(item[label])
    if kind == "subscription":
        if (
            not item.get("renewal_date")
            or {"quantity", "reorder_at", "unit", "warranty_until", "purchased_on"} & item.keys()
        ):
            raise ValueError(STOCK_ERROR)
    else:
        if (
            "renewal_date" in item
            or "quantity" not in item
            or item.get("purchased_on", "") > item["date"]
            or item.get("warranty_until", "9999-12-31") < item.get("purchased_on", "")
            or (("amount" in item or "merchant" in item) and not item.get("purchased_on"))
        ):
            raise ValueError(STOCK_ERROR)
        if kind == "consumable" and not item.get("unit"):
            raise ValueError(STOCK_ERROR)
        if kind == "asset" and (int(item["quantity"]) != item["quantity"] or "reorder_at" in item):
            raise ValueError(STOCK_ERROR)
        if item["action"] == "create" and item.get("purchased_on") and not item["quantity"]:
            raise ValueError(STOCK_ERROR)


def prepare_change(item, action, fields):
    item.pop("movement", None)
    if action == "edit":
        restricted = {"inventory_type", "unit", "purchased_on"}
        if item["inventory_type"] != "subscription":
            restricted.update({"merchant", "currency", "amount"})
        if any(k in fields and fields[k] != item.get(k) for k in restricted):
            raise ValueError(STOCK_ERROR)
    if action not in ("purchase", "consume"):
        return False
    effective = fields.pop("date", day())
    allowed = {"quantity", "unit"}
    if action == "purchase":
        allowed.update({"merchant", "purchased_on", "currency", "amount", "warranty_until"})
    if (
        fields.keys() - allowed
        or item["inventory_type"] == "subscription"
        or not item["date"] <= effective <= day()
        or fields.get("unit", item.get("unit")) != item.get("unit")
        or fields.get("quantity", 0) <= 0
    ):
        raise ValueError(STOCK_ERROR)
    change = fields.pop("quantity") * (1 if action == "purchase" else -1)
    balance = Decimal(str(item["quantity"])) + Decimal(str(change))
    if balance < 0 or balance > 10**15 or Decimal(str(float(balance))) != balance:
        raise ValueError(STOCK_ERROR)
    if action == "purchase":
        for k in ("merchant", "amount", "currency", "warranty_until"):
            item.pop(k, None)
        fields.setdefault("purchased_on", effective)
        if fields["purchased_on"] < item.get("purchased_on", ""):
            raise ValueError(STOCK_ERROR)
    item.update(fields)
    item.update(quantity=float(balance), movement=change, date=effective)
    return True


def groups(db, scope, today, through, query="", since="", history=False):
    result = {k: [] for k in ("items", "low_stock", "warranties", "renewals", "purchases")}
    rows = list(events(db, scope=scope, kinds=("inventory",), history=history, as_of=day()))
    latest = {}
    for r in sorted(rows, key=lambda i: i["version"]):
        latest[r["record_id"]] = r
    selected = {
        k
        for k, r in latest.items()
        if not query
        or any(normalized(query) in normalized(t) for t in [r["name"], *r.get("aliases", [])])
    }
    for r in latest.values():
        if r["status"] != "active" or r["record_id"] not in selected:
            continue
        result["items"].append(r)
        if r["inventory_type"] == "consumable" and r["quantity"] <= r.get("reorder_at", 0):
            result["low_stock"].append(r)
        if today <= r.get("renewal_date", "") <= through:
            result["renewals"].append(r)
        if r.get("quantity") and today <= r.get("warranty_until", "") <= through:
            result["warranties"].append(r)
    if history:
        for r in rows:
            if (
                r["record_id"] in selected
                and r["action"] in {"purchase", "create"}
                and r.get("purchased_on")
                and since <= r["purchased_on"] <= today
            ):
                row = {
                    k: r[k]
                    for k in (
                        "name",
                        "scope",
                        "record_id",
                        "version",
                        "amount",
                        "currency",
                        "merchant",
                        "unit",
                        "purchased_on",
                    )
                    if k in r
                }
                row["quantity"] = r.get("movement", r["quantity"])
                result["purchases"].append(row)
    for k in ("items", "low_stock"):
        result[k].sort(key=lambda x: (normalized(x["name"]), x["record_id"]))
    result["purchases"].sort(
        key=lambda x: (x["purchased_on"], x["record_id"], x["version"]), reverse=True
    )
    result["renewals"].sort(key=lambda x: (x["renewal_date"], x["record_id"]))
    result["warranties"].sort(key=lambda x: (x["warranty_until"], x["record_id"]))
    return result


def inventory_status(vault, *, today, scope="", days_ahead=30, since="", query="", limit=10, offset=0):
    check_text([scope, query])
    through = window(today, days_ahead)
    if since:
        valid_date(since)
        if since > today:
            raise ValueError(DATE_ERROR)
    with task_store.connection(vault.root) as db:
        result = groups(db, scope, today, through, query, since, history=True)
    guidance = ""
    if query and not result["items"]:
        guidance = (
            "No active item matched this name or alias. For all subscriptions, warranties or low stock, "
            "omit query and keep the same scope. "
        )
    return dict(
        today=today,
        through=through,
        notice=guidance + "Current stock. Low stock is a suggestion only. "
        "Purchases through today include archived items and exclude adjustments. Amount is the total "
        "for one purchase in its recorded currency. Check list_commitments for shopping tasks. "
        "Use list_records before changes. No order, payment, task or notification created.",
        **_sections(result, limit, offset, False),
    )
