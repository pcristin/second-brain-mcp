#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.eval_recall import load_cases
from scripts.retrieval_metrics import release_dataset, release_report, score_case
from second_brain_mcp.metrics import record_metric
from scripts.eval_corpus import evaluation_path, evaluation_root
from second_brain_mcp.server import Vault


class FixtureOpenAIClient:
    embedding_provider = "fixture"
    embedding_implementation = "semantic-eval-v2"

    def __init__(self):
        self.embedding_calls = []

    def embed_text(self, text: str, model: str, dimensions: int) -> list[float]:
        self.embedding_calls.append((text, model, dimensions))
        lower = text.lower()
        base = [0.0, 0.0, 0.0]
        if "\n" in text:
            if "clover openclaw gateway and sqlite storage" in lower:
                base[0] = 1.0
            elif "clover embedding hash upgrade regression repair" in lower:
                base[1] = 1.0
            elif "clover ranking policy for meta retrieval pages" in lower:
                base[2] = 1.0
        else:
            if any(term in lower for term in ("sqlite", "json", "vector search", "cache path")):
                base[0] = 1.0
            if any(term in lower for term in ("schema-upgrade", "regression", "valid embeddings")):
                base[1] = 1.0
            if any(term in lower for term in ("meta retrieval", "score multiplier", "demotes meta")):
                base[2] = 1.0
        if not any(base):
            base = [0.3, 0.3, 0.3]
        return (base + [0.0] * dimensions)[:dimensions]


def load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        os.environ.setdefault(key, value.strip().strip("\"'"))


def evaluate_dataset(
    root: Path,
    vault: Vault,
    cases: list[dict[str, Any]],
    limit: int,
    mode: str,
    *,
    prepare_index: bool = False,
) -> dict[str, Any]:
    if prepare_index:
        vault.reindex_embeddings()
    reports = []
    for case in cases:
        results = vault.semantic_search_wiki(case["query"], limit=limit)
        reports.append(score_case(root, case, results, limit))
    return {**release_dataset(reports, limit, mode), "lineage": vault._embedding_lineage().as_dict()}


def _fresh_vault(root: Path, *, openai_client: Any | None = None) -> tuple[tempfile.TemporaryDirectory, Vault, Path]:
    temp_dir = tempfile.TemporaryDirectory()
    eval_root = Path(temp_dir.name) / "vault"
    shutil.copytree(root / "wiki", eval_root / "wiki")
    return temp_dir, Vault(eval_root, openai_enabled=True, openai_client=openai_client), eval_root


def evaluate(root: Path, cases_path: Path, limit: int, *, openai_client: Any | None = None) -> dict[str, Any]:
    started = time.monotonic()
    cases = load_cases(cases_path)
    evaluation_mode = "real" if openai_client is None else "fixture"
    if evaluation_mode == "fixture":
        temp_dir, fresh_vault, eval_root = _fresh_vault(
            root,
            openai_client=openai_client,
        )
        try:
            fresh = evaluate_dataset(
                eval_root,
                fresh_vault,
                cases,
                limit,
                "fixture_fresh",
                prepare_index=True,
            )
            warm = evaluate_dataset(
                eval_root,
                Vault(
                    eval_root,
                    openai_enabled=True,
                    openai_client=openai_client,
                ),
                cases,
                limit,
                "fixture_warm",
                prepare_index=False,
            )
            datasets = [fresh, warm]
        finally:
            temp_dir.cleanup()
    else:
        real_vault = Vault(root, openai_enabled=True)
        datasets = [
            evaluate_dataset(
                root,
                real_vault,
                cases,
                limit,
                "real",
                prepare_index=False,
            )
        ]
    space_ids = {
        str(dataset["lineage"]["space_id"])
        for dataset in datasets
    }
    comparable = len(space_ids) == 1
    report = release_report(datasets)
    report.update(evaluation_mode=evaluation_mode, comparable=comparable, model=report["lineage"]["model"])
    report["passed"] = (
        report["passed"] and comparable
        and all(dataset["lineage"] == report["lineage"] for dataset in datasets)
        and all(dataset["case_count"] == len(cases) for dataset in datasets)
    )
    if evaluation_mode == "real":
        record_metric(
            root,
            "eval_run",
            name="semantic_openai",
            ok=bool(report["passed"]),
            case_count=len(cases),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=None,
                        help="Explicit vault to evaluate; default uses an isolated synthetic corpus")
    parser.add_argument("--cases", type=Path, default=Path("tests/evals/semantic_cases.jsonl"))
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--mode", choices=("fixture", "real"), default=None)
    args = parser.parse_args()
    if args.env_file is not None or args.root is not None:
        load_env_file(args.env_file or args.root / ".env.local")
    mode = args.mode or (
        "real"
        if os.environ.get("SECOND_BRAIN_SEMANTIC_EVAL_REAL_OPENAI") == "1"
        else "fixture"
    )
    if mode == "real" and args.root is None:
        parser.error("--mode real requires an explicit --root")
    client = None if mode == "real" else FixtureOpenAIClient()
    with evaluation_root(args.root) as root:
        report = evaluate(root, evaluation_path(root, args.cases), args.limit, openai_client=client)
    report["corpus"] = "synthetic" if args.root is None else "explicit_vault"
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
