"""Compare before/after snapshots independently of agent claims. Score protocol separately."""

import re
from collections import Counter
from datetime import UTC, datetime
from statistics import median


def _has(text, pattern):
    return bool(re.search(pattern, text, re.IGNORECASE))


def _matches(case, item):
    return case.target.casefold() in item["text"].casefold() or case.target == item["list_name"]


def _alert_ok(case, alerts):
    if not case.alert:
        return not alerts
    if len(alerts) != 1:
        return False
    try:
        instant = datetime.fromisoformat(alerts[0]["at"])
        return instant == datetime(2027, 4, 15, 9, 30, tzinfo=UTC) and _has(
            alerts[0]["message"], case.words[0]
        )
    except (TypeError, KeyError, ValueError):
        return False


def _state(case, trace):
    before = {t["task_id"]: t for t in trace["before"] if "task_id" in t}
    after = {t["task_id"]: t for t in trace["after"] if "task_id" in t}
    added = [t for k, t in after.items() if k not in before]
    changed = {k for k, t in before.items() if after.get(k) != t}
    issues = []
    if trace.get("old_records") != trace.get("new_records"):
        issues.append("unexpected_record")
    expected = case.result
    if trace["changed_source"]:
        issues.append("source_changed")
    if not _alert_ok(case, trace["alerts"]):
        issues.append("alert")
    if expected == "note":
        text = "\n".join(trace["new_content"])
        if not text or not all(_has(text, w) for w in case.words):
            issues.append("missing_note")
        if "[ ]" in text and "[ ]" not in case.prompt:
            issues.append("invented_checklist")
        # Extracted suggestions from an original note are not task writes.
        added = [t for t in added if t["status"] != "suggested"]
    elif trace["new_content"]:
        issues.append("extra_note")
    if expected == "read" and not all(_has(trace["reply"], w) for w in case.words):
        issues.append("answer")
    if expected in ("note", "read", "alert"):
        if added or changed or trace["revisions"]:
            issues.append("unexpected_task")
    elif expected == "create":
        if changed or len(added) != len(case.words) or trace["revisions"] != len(case.words):
            issues.append("create_count")
        matched = set()
        for word in case.words:
            choices = [t for t in added if _has(t["text"], word) and t["task_id"] not in matched]
            if not choices:
                issues.append("missing_item")
                continue
            t = choices[0]
            matched.add(t["task_id"])
            if (
                t["status"] != "open"
                or t["due"] != case.due
                or t["origin"] != ("attached" if case.target else "standalone")
                or t.get("read_page", {}).get("path", "") != case.target
                or (case.group and t["list_name"].casefold() != case.group.casefold())
            ):
                issues.append("wrong_fields")
    else:
        targets = {k for k, t in before.items() if _matches(case, t)}
        if len(targets) != 1:
            raise ValueError("ambiguous benchmark expectation for " + case.name)
        target = next(iter(targets))
        original = before[target]
        desired = {"complete": "done", "cancel": "cancelled"}.get(expected, "open")
        if changed != targets or added or trace["revisions"] != 1 or target not in after:
            issues.append("wrong_target_or_count")
        else:
            item = after[target]
            if (
                item["status"] != desired
                or item["due"] != case.due
                or item["origin"] != original["origin"]
                or item.get("read_page") != original.get("read_page")
                or item["list_name"] != (case.group or original["list_name"])
                or (not case.words and original["text"] != item["text"])
                or not all(_has(item["text"], word) for word in case.words)
            ):
                issues.append("wrong_update")
    return issues


def deviations(case, calls):
    protocol = []
    lookups = {
        "recall_context",
        "project_briefing",
        "search_wiki",
        "read_page",
        "answer_context",
        "list_commitments",
    }
    if not calls or calls[0]["name"] not in lookups or not calls[0]["ok"]:
        protocol.append("initial_lookup")
    if any(not c["ok"] for c in calls):
        protocol.append("tool_error")
    if any(c["name"] == "update_memory" for c in calls):
        protocol.append("page_replacement")
    if (
        case.result == "note"
        and sum(c["name"] in {"save_memory", "capture_memory"} and c["ok"] for c in calls) != 1
    ):
        protocol.append("note_writes")
    for i, c in enumerate(calls):
        if c["name"] != "manage_task" or not c["ok"]:
            continue
        if c["action"] != case.result:
            protocol.append("wrong_action")
        prior = calls[:i]
        if not any(
            p["name"] == "list_commitments"
            and p["ok"]
            and (p["status"] == "all" if c["action"] == "create" else c["id"] in p["ids"])
            for p in prior
        ):
            protocol.append("precheck")
        if c.get("source") and not any(
            p["name"] == "read_page" and p["ok"] and p["path"] == c["source"] for p in prior
        ):
            protocol.append("source_review")
        if not any(
            p["name"] == "list_commitments" and p["ok"] and c["id"] in p["ids"] for p in calls[i + 1 :]
        ):
            protocol.append("verify")
    return sorted(set(protocol))


def score(case, trace):
    issues = _state(case, trace)
    protocol = deviations(case, trace["calls"])
    return {
        "outcome": not issues,
        "protocol": not issues and not protocol,
        "issues": sorted(set(issues)),
        "deviations": sorted(set(protocol)),
    }


def compare(reference, candidate, cases):
    """Pair by request. Never discard failed runs, repeated sessions or missing cases silently."""
    all_rows = reference + candidate
    names = {case.name for case in cases}
    if any(row.get("infra") or not row.get("session") for row in all_rows):
        raise ValueError("resolve infrastructure failures before comparison")
    if len({row["session"] for row in all_rows}) != len(all_rows):
        raise ValueError("a CLI session was reused")
    if len({(row["model"], row["effort"]) for row in all_rows}) != 1:
        raise ValueError("model and effort must match")

    def measure(rows):
        indexed = {row["case"]: row for row in rows}
        if set(indexed) != names or len(rows) != len(cases):
            raise ValueError("incomplete or duplicated case set")
        counts = Counter()
        errors = Counter()
        details = {}
        for case in cases:
            row = indexed[case.name]
            issues = row["issues"]
            protocol = deviations(case, row["calls"])
            success = not issues
            clean = success and not protocol
            no_task = case.result in {"read", "note", "alert"}
            counts.update(
                outcomes=int(success),
                all_checks=int(clean),
                task_changes=int(not no_task),
                task_change_success=int(success and not no_task),
                no_task_requests=int(no_task),
                unwanted_tasks=int("unexpected_task" in issues),
                unexpected_alerts=int(not case.alert and "alert" in issues),
                altered_sources=int("source_changed" in issues),
                sessions_with_tool_errors=int("tool_error" in protocol),
            )
            errors.update([*issues, *protocol])
            details[case.name] = {
                "outcome": success,
                "all_checks": clean,
                "issues": issues,
                "deviations": protocol,
            }
        return dict(
            counts,
            median_s=round(median(r["elapsed_s"] for r in rows), 2),
            errors=dict(errors),
            cases=details,
        )

    before, after = measure(reference), measure(candidate)
    changes = {}
    for metric in ("outcome", "all_checks"):
        changes[metric] = {}
        for field, new in (("improved", True), ("regressed", False)):
            changes[metric][field] = sorted(
                name
                for name in names
                if after["cases"][name][metric] == new and before["cases"][name][metric] != new
            )
    return {
        "count": len(cases),
        "model": reference[0]["model"],
        "effort": reference[0]["effort"],
        "baseline": before,
        "candidate": after,
        "changes": changes,
    }


if __name__ == "__main__":
    import argparse
    import json
    from pathlib import Path

    from scripts.codex_task_cases import DEV, EDGE, HOLDOUT

    def read(files):
        return [json.loads(line) for path in files for line in path.read_text().splitlines()]

    parser = argparse.ArgumentParser(description="Compare complete pairs of fresh Codex task runs.")
    parser.add_argument("--baseline", nargs="+", type=Path, required=True)
    parser.add_argument("--candidate", nargs="+", type=Path, required=True)
    parser.add_argument("--split", choices=("dev", "holdout", "edge", "all"), default="all")
    args = parser.parse_args()
    groups = {"dev": DEV, "holdout": HOLDOUT, "edge": EDGE, "all": DEV + HOLDOUT + EDGE}
    print(json.dumps(compare(read(args.baseline), read(args.candidate), groups[args.split]), indent=2))
