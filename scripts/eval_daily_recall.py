#!/usr/bin/env python3
"""Offline daily-use regression: synthetic pages only, no live vault or provider."""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp.vault import Vault
from scripts.retrieval_metrics import score_case, summarize

FIXTURE = Path(__file__).resolve().parents[1] / "tests/evals/daily_recall.json"


def populate(root: Path, fixture: dict) -> dict[str, str]:
    pages = list(fixture["pages"])
    pages.extend({
        "id": f"workshop-notice-{index:03d}", "title": fixture["noise_title"],
        "body": fixture["noise_body"], "scope": fixture["noise_scope"], "created": fixture["noise_created"],
    } for index in range(fixture["noise_count"]))
    paths = {}
    for page in pages:
        path = page.get("path", f"wiki/decisions/{page['id']}.md")
        paths[page["id"]] = path
        metadata = {"title": page["title"], "type": "decision", "status": "active",
                    "privacy": "personal", "created": page["created"]}
        metadata.update({key: page[key] for key in (
            "scope", "valid_from", "valid_until", "supersedes", "superseded_by"
        ) if key in page})
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("---\n" + "".join(f"{key}: {value}\n" for key, value in metadata.items())
                          + f"---\n# {page['title']}\n\n{page['body']}\n")
    return paths


def evaluate() -> dict:
    fixture = json.loads(FIXTURE.read_text())
    limit = max([5] + [case["k"] for case in fixture["cases"]])
    reports = []
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        paths = populate(root, fixture)
        vault = Vault(root, openai_enabled=False)
        vault.rebuild_retrieval_index()
        for case in fixture["cases"]:
            started = time.monotonic()
            # Explicit as_of requests intentionally exclude historical pages.
            as_of = None if case["id"] == "historical" else fixture["as_of"]
            result = vault.recall_context(case["query"], mode="fast", limit=limit,
                scope=case.get("scope"), as_of=as_of, include_recent=False)
            labelled = {**case, "expected_paths": [paths[key] for key in case["expected"]]}
            row = score_case(root, labelled, result["recommended_context"], limit,
                             degraded=result.get("degraded", False))
            if row["expected_paths"]:
                covered = set(row["expected_paths"]).issubset(row["top_paths"][:case["k"]])
            else:
                covered = row["outcome"] == "abstention"
            isolated = all(not item["path"].startswith("wiki/sources/") for field in
                           ("recommended_context", "recent_context", "related_context") for item in result[field])
            reports.append({**row, "passed": covered and isolated,
                            "elapsed_ms": round((time.monotonic()-started)*1000, 2),
                            "degraded_reasons": result.get("degraded_reasons", [])})
    return {**summarize(reports, limit), "fixture_version": fixture["version"],
            "passed": bool(reports) and all(row["passed"] for row in reports),
            "passing_cases": sum(row["passed"] for row in reports),
            "limitations": "Synthetic fast recall; no provider latency or live SLO claim."}


if __name__ == "__main__":
    report = evaluate()
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["passed"] else 1)
