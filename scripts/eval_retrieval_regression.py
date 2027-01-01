#!/usr/bin/env python3
"""Check one offline pass of the v2 development questions against reviewed results."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from benchmarks.retrieval.client import AdapterError
from benchmarks.retrieval.protocol import settings_for
from benchmarks.retrieval.report import validate_rows
from benchmarks.retrieval.run import record_md
from scripts.build_retrieval_corpus import unique_members


BASELINE = ROOT / "benchmarks/retrieval/development-baseline.json"
SETTINGS = settings_for("natural")


def exceptions(values, possible, *, pairs=True):
    """Only allow distinct, labelled misses from the pinned split."""
    if not isinstance(values, list):
        raise ValueError("expected a list of baseline exceptions")
    result = set()
    for value in values:
        if pairs and isinstance(value, list) and len(value) == 2 and all(isinstance(v, str) for v in value):
            key = tuple(value)
        elif not pairs and isinstance(value, str):
            key = value
        else:
            raise ValueError("malformed baseline exception")
        if key not in possible or key in result:
            raise ValueError("unknown or repeated baseline exception")
        result.add(key)
    return result


def pairs_json(items):
    return [list(item) for item in sorted(items)]


def assess(rows, digests, baseline):
    """Protect each source and excerpt, including partial answers to multi-page questions."""
    workload = {
        "corpus_manifest_sha256": digests["corpus_manifest_sha256"],
        "query_sha256": digests["query_sha256"],
        "case_digest": baseline["case_digest"],
        "questions": len(rows),
        "k": SETTINGS["k"],
        "characters_per_rank": SETTINGS["characters_per_rank"],
    }
    if (set(baseline) != workload.keys() | {"missing_pages", "missing_excerpts_on_hits", "negative_hits"}
            or any(baseline[k] != value for k, value in workload.items())):
        raise ValueError("development workload or budget changed, review the baseline")
    validate_rows({
        "suite": "development", "engines": ["second"], "repetitions": 1, "settings": SETTINGS,
        "questions": len(rows), "case_digest": baseline["case_digest"],
    }, rows)

    required, absent, unquoted, negatives, hits = set(), set(), set(), set(), set()
    for row in rows:
        name, ranks = row["id"], row["ranks"]
        if row["error"]:
            raise ValueError(f"{name} search failed ({row['error']})")
        if not row["expected"]:
            negatives.add(name)
            if ranks:
                hits.add(name)
            continue
        quoted = {ranks[i - 1] for i in row["evidence_ranks"]}
        for path in row["expected"]:
            required.add((name, path))
            if path not in ranks:
                absent.add((name, path))
            elif path not in quoted:
                unquoted.add((name, path))

    page_gaps = exceptions(baseline["missing_pages"], required)
    quote_gaps = exceptions(baseline["missing_excerpts_on_hits"], required - page_gaps)
    previous_hits = exceptions(baseline["negative_hits"], negatives, pairs=False)
    missing_quotes = absent | unquoted
    lost_pages = absent - page_gaps
    lost_quotes = missing_quotes - page_gaps - quote_gaps
    answerable = len(rows) - len(negatives)
    affected = {name for name, _ in lost_pages | lost_quotes} | (hits - previous_hits)
    return {
        "passed": not affected,
        "answerable": answerable,
        "complete_pages": answerable - len({name for name, _ in absent}),
        "complete_excerpts": answerable - len({name for name, _ in missing_quotes}),
        "required_sources": len(required),
        "retrieved_sources": len(required - absent),
        "matched_excerpts": len(required - missing_quotes),
        "negative_questions": len(negatives), "negative_hits": len(hits),
        "lost_pages": pairs_json(lost_pages), "lost_excerpts": pairs_json(lost_quotes),
        "new_negative_hits": sorted(hits - previous_hits),
        "diagnostics": [
            {key: row[key] for key in ("id", "ranks", "evidence_ranks")}
            for row in sorted(rows, key=lambda r: r["id"]) if row["id"] in affected
        ],
        "observed": {
            **workload, "missing_pages": pairs_json(absent),
            "missing_excerpts_on_hits": pairs_json(unquoted), "negative_hits": sorted(hits),
        },
    }


def evaluate():
    baseline = json.loads(BASELINE.read_bytes(), object_pairs_hook=unique_members)
    rows = []
    with tempfile.TemporaryDirectory() as scratch:
        count, digests, _ = record_md("development", ["second"], None, scratch, 1, rows.append, SETTINGS)
    if count != len(rows):
        raise ValueError("incomplete search results")
    return assess(rows, digests, baseline)


def main():
    try:
        result = evaluate()
    except (ValueError, AdapterError) as exc:
        result = {"passed": False, "error": str(exc)}
    except (OSError, KeyError, TypeError) as exc:
        result = {"passed": False, "error": f"check adapter and baseline format ({type(exc).__name__})"}
    if not result["passed"]:
        result["rerun"] = "uv run --locked python scripts/eval_retrieval_regression.py"
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
