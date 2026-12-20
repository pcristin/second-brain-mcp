"""Replay labeled Russian questions through local MCP handlers. No real memories or providers."""

import argparse
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault


def run(split):
    with TemporaryDirectory(prefix="reminder-eval-") as tmp:
        root = Path(tmp)
        (root / "wiki").mkdir()
        return evaluate(split, root)


def evaluate(split, root):
    def call(tool_name, **args):
        result = tool.execute(tool_name, args)
        if result.is_error:
            raise RuntimeError(f"Fixture call failed for {tool_name}")
        return result.structured_content

    data = (APP / "tests/evals/russian_reminders.tsv").read_text().splitlines()
    tool = ToolExecutor(Vault(root, write_enabled=True, openai_enabled=False))
    cases = []
    for line_no, line in enumerate(data, 1):
        if line.startswith("#"):
            continue
        group, expected, topic, question, *message = line.split("\t")
        if group != split:
            continue
        scope = f"sample-{line_no}"
        record = call(
            "manage_record",
            action="create",
            operation_id=scope,
            scope=scope,
            kind="reminder",
            name=topic,
            value=message[0] if message else "Захвати зелёную папку",
        )["record"]
        cases.append((line_no, expected == "1", record, question))

    tool = ToolExecutor(Vault(root, write_enabled=True, openai_enabled=False))
    misses, unwanted = [], []
    for line_no, expected, record, question in cases:
        fields = {"scope": record["scope"]}
        result = call("recall_context", query=question, compact=True, mode="fast", **fields)
        preview = result.get("personal_context", {})
        records = preview.get("items", [])
        actions = preview.get("acknowledge_after_showing", [])
        listed = call("list_records", matching=question, **fields)["items"]
        if records != listed or records not in ([], [record]):
            raise AssertionError(f"Record visibility mismatch at line {line_no}")
        if [item["record_id"] for item in records] != [a["record_id"] for a in actions]:
            raise AssertionError(f"Acknowledgment mismatch at line {line_no}")
        if expected and not records:
            misses.append(line_no)
        if not expected and records:
            unwanted.append(line_no)

    positives = sum(expected for _, expected, _, _ in cases)
    return {
        "questions": len(cases),
        "positives": positives,
        "matched": positives - len(misses),
        "negatives": len(cases) - positives,
        "false_triggers": len(unwanted),
        "missed_lines": misses,
        "false_trigger_lines": unwanted,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    # (positive count, negative count, minimum correct matches) from the accepted replay.
    targets = {"dev": (50, 50, 45), "holdout": (50, 50, 45), "validation": (40, 40, 37)}
    parser.add_argument("--split", choices=(*targets, "all"), default="all")
    split = parser.parse_args().split
    results = {s: run(s) for s in targets if split in ("all", s)}
    print(json.dumps(results, indent=2))
    for group, row in results.items():
        positive_count, negative_count, minimum = targets[group]
        if row["positives"] != positive_count or row["negatives"] != negative_count:
            raise SystemExit(f"Incomplete fixture for {group}")
        if row["false_triggers"] or row["matched"] < minimum:
            raise SystemExit(f"Regression in {group}")
