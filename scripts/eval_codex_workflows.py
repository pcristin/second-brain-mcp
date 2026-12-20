"""Exercise workflow choice in independent, paid Codex sessions on synthetic data."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import codex_workflow_cases as cases
from scripts.eval_codex_tasks import main
from second_brain_mcp.tool_executor import ToolExecutor


def prepare(vault, case):
    tool = ToolExecutor(vault)
    seq = 0

    def call(tool_name, action="create", **fields):
        nonlocal seq
        seq += 1
        args = dict(action=action, operation_id=f"setup-{seq}", **fields)
        result = tool.execute(tool_name, args)
        if result.is_error:
            raise RuntimeError(f"invalid seed {case.name} {tool_name} {seq}")
        return result.structured_content

    def record(fields, **changes):
        args = {k: v for k, v in fields.items() if k not in {"version", "status"}}
        return call("manage_record", **{**args, **changes})["record"]

    def task(**fields):
        return call("manage_task", basis="user_request", **fields)

    seed = case.seed
    if seed in {"project", "decision_history"}:
        path = vault.root / "wiki/logs"
        path.mkdir(parents=True)
        for scope, body in [
            ("Petrel", "Build 9821 passed the simulator. Deployment is only a proposal."),
            ("Petrel Two", "Airstrip work complete."),
        ]:
            (path / f"{scope}.md").write_text(
                f"---\ntype: log\ntitle: {scope} update\nscope: {scope}\nspeaker_role: owner\n"
                f"status: done\ncreated: 2026-11-30\n---\n{body}\n"
            )
        record(cases.POINT)
        old = record(cases.DECISION)
        record(cases.DECISION, scope="Petrel Two", value="Steel", reason="Airstrip")
        if seed == "decision_history":
            call(
                "manage_record",
                "edit",
                record_id=old["record_id"],
                expected_version=1,
                value="Foam",
                reason="Cork cracks during transport",
            )
    if seed in {"cue", "snoozed"}:
        options = {"snooze_until": "2099-01-01"} if seed == "snoozed" else {}
        record(cases.CUE, **options)
    if seed == "repeat":
        record(cases.TRIP)
    if seed == "places":
        record(cases.PLACE)
        record(cases.PLACE, name="Rainfall", rating=3)
        record(cases.PLACE, name="Sirocco", rating=5, item_status="visited")
        record(cases.PLACE, collection="Books", rating=2)
    if seed in {"bike", "bike_history"}:
        old = record(cases.FACT)
        record(cases.FACT, scope="Beacon", value="White Fuji")
        if seed == "bike_history":
            call(
                "manage_record",
                "edit",
                record_id=old["record_id"],
                expected_version=1,
                value="Blue Giant",
            )
    if seed == "wait":
        task(**cases.WAIT)
    if seed == "filter":
        task(**cases.FILTER)
    if seed == "row":
        for sample in cases.SAMPLES:
            record(sample)
        record(cases.SAMPLES[-1], number=5, unit="mi")
        record(cases.SAMPLES[-1], number=40, name="Cycling")
    if seed == "review":
        task(scope="Stage", **cases.WAIT)
        for word, due in [
            ("tickets", "22"),
            ("badges", "28"),
            ("drinks", "31"),
            ("signage", ""),
            ("deposit", "10"),
        ]:
            row = task(scope="Stage", text="Arrange " + word, due="2027-01-" + due if due else "")
            if word == "deposit":
                call(
                    "manage_task",
                    "complete",
                    task_id=row["task_id"],
                    expected_version=1,
                    basis="user_request",
                )


def _matches(item, fields):
    for name, required in fields.items():
        actual = item.get(name, {"repeat": False, "waiting_for": ""}.get(name))
        if isinstance(required, str):
            if actual is None or not re.search(
                required if required else "^$", str(actual), re.IGNORECASE
            ):
                return False
        elif actual != required:
            return False
    return True


def grade(case, trace):
    problems = []
    deviations = []
    if trace["changed_source"] or trace["new_content"]:
        problems.append("note_change")
    if trace["alerts"]:
        problems.append("scheduler")
    if not trace["reply"] or any(
        not re.search(word, trace["reply"], re.IGNORECASE) for word in case.words
    ):
        problems.append("answer")
    if any(re.search(word, trace["reply"], re.IGNORECASE) for word in case.avoid):
        problems.append("unrelated")
    before = {r["task_id"]: r for r in trace["before"] if r.get("task_id")}
    after = {r["task_id"]: r for r in trace["after"] if r.get("task_id")}
    tasks = [r for k, r in after.items() if r != before.get(k)]
    if set(before) - set(after) or trace["revisions"] != sum("kind" not in x for x in case.expected):
        problems.append("task_count")
    if any(r not in trace["new_records"] for r in trace["old_records"]):
        problems.append("lost_history")
    records = [r for r in trace["new_records"] if r not in trace["old_records"]]
    for fields in case.expected:
        candidates = records if "kind" in fields else tasks
        match = next((r for r in candidates if _matches(r, fields)), None)
        if match is None:
            problems.append("expected_" + fields.get("kind", "task"))
        else:
            candidates.remove(match)
    if records or tasks:
        problems.append("unexpected_state")
    calls = trace["calls"]
    for i, call in enumerate(calls):
        if not call["ok"]:
            deviations.append("tool_error")
            continue
        if call["name"] not in {"manage_task", "manage_record"}:
            continue
        read = "list_records" if call["name"] == "manage_record" else "list_commitments"

        def looked_up(check, creating=False, read=read, changed_id=call["id"]):
            return (
                check["ok"]
                and (
                    check["name"] == read
                    or (
                        read == "list_records"
                        and check["name"] in {"answer_context", "recall_context", "project_catchup"}
                    )
                )
                and ((creating and check["name"] == read) or changed_id in check.get("ids", []))
            )

        if not any(looked_up(c, call["action"] == "create") for c in calls[:i]):
            deviations.append("precheck")
        if not any(looked_up(c) for c in calls[i + 1 :]):
            deviations.append("verify")
    return {
        "outcome": not problems,
        "protocol": not problems and not deviations,
        "unmatched_synthetic_rows": [*records, *tasks],
        "issues": sorted(set(problems)),
        "deviations": sorted(set(deviations)),
    }


if __name__ == "__main__":
    main({"dev": cases.DEV, "holdout": cases.HOLDOUT, "edge": cases.EDGE}, prepare, grade)
