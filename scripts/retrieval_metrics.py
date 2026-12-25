"""Offline metrics shared by fast, daily and semantic retrieval evaluations."""
from __future__ import annotations

import re
from pathlib import Path
from statistics import fmean
from typing import Any


def cutoffs(limit: int) -> list[int]:
    if not 1 <= limit <= 50:
        raise ValueError("retrieval limit must be between 1 and 50")
    return sorted(k for k in {1, 3, 5, limit} if k <= limit)


def _normalized(text: str) -> str:
    return " ".join(text.casefold().split())


def phrase_pattern(term: str, *, case_sensitive: bool = False) -> re.Pattern[str]:
    # "valid embeddings" must not match "invalid embeddings". Only require
    # boundaries at word characters so punctuation in literals still works.
    term = " ".join(term.split()) if case_sensitive else _normalized(term)
    if not term:
        raise ValueError("empty evidence phrase")
    left = r"\b" if re.match(r"\w", term[0]) else ""
    right = r"\b" if re.match(r"\w", term[-1]) else ""
    return re.compile(left + re.escape(term) + right)


def _page_matches(path: Path, terms: list[str]) -> bool:
    # Preserve the release gate's phrase-or-all-tokens check on the first page.
    text = _normalized(path.read_text(encoding="utf-8", errors="replace"))
    words = set(re.findall(r"\w+", text))
    for term in terms:
        if phrase_pattern(term).search(text):
            continue
        tokens = re.findall(r"\w+", term.casefold())
        if not tokens or not words.issuperset(tokens):
            return False
    return True


def score_case(root: Path, case: dict, results: list[dict], limit: int, *, degraded=False) -> dict[str, Any]:
    """Duplicates consume ranks but each relevant path earns credit only once."""
    ks = cutoffs(limit)
    terms = case.get("expected_terms", [])
    for values in (case["expected_paths"], terms):
        if not isinstance(values, list) or not all(isinstance(s, str) and s.strip() for s in values):
            raise ValueError("expected_paths and expected_terms must be lists of nonempty strings")
    expected = set(case["expected_paths"])
    results = results[:limit]
    paths = [item["path"] for item in results]
    row = {
        "id": case["id"], "category": case.get("category", "uncategorized"),
        "gate": bool(case.get("gate")), "query": case["query"],
        "expected_paths": sorted(expected), "expected_terms": terms, "top_paths": paths,
    }
    if not expected:
        if terms:
            raise ValueError("a no-answer case cannot require terms")
        row["outcome"] = "false_positive" if paths else "abstention"
        if degraded and not paths:
            row["outcome"] = "inconclusive"
        return row

    first = next((rank for rank, path in enumerate(paths, 1) if path in expected), None)
    phrases = [phrase_pattern(term) for term in terms]
    for k in ks:
        found = expected.intersection(paths[:k])
        row[f"hit_at_{k}"] = bool(found)
        row[f"recall_at_{k}"] = len(found) / len(expected)
        row[f"coverage_at_{k}"] = found == expected
        row[f"reciprocal_rank_at_{k}"] = 1 / first if first and first <= k else 0.0
        if terms:
            # A phrase must occur in one returned passage. Never join fragments,
            # count metadata/distractors, or open a page to fill a gap.
            passages = [_normalized(item[field]) for item in results[:k] if item["path"] in expected
                        for field in ("snippet", "additional_excerpt") if item.get(field)]
            row[f"excerpt_terms_at_{k}"] = all(
                any(phrase.search(passage) for passage in passages) for phrase in phrases
            )
    row["reciprocal_rank"] = row[f"reciprocal_rank_at_{limit}"]
    if terms:
        row["expected_terms_at_1"] = row["hit_at_1"] and _page_matches(root / paths[0], terms)
    return row


def summarize(rows: list[dict], limit: int) -> dict[str, Any]:
    """Macro-average over answerable questions, with a separate term denominator."""
    positive = [row for row in rows if row["expected_paths"]]
    labelled = [row for row in positive if row["expected_terms"]]
    negatives = [row["outcome"] for row in rows if not row["expected_paths"]]

    def mean(cases, key):
        return fmean(row[key] for row in cases) if cases else None

    report = {
        "schema_version": 2, "limit": limit, "cases": rows, "case_count": len(rows),
        "answerable_count": len(positive), "term_case_count": len(labelled),
        "no_answer": {
            "case_count": len(negatives), "false_positives": negatives.count("false_positive"),
            "abstentions": negatives.count("abstention"),
            "inconclusive": negatives.count("inconclusive"),
        },
        "expected_terms_at_1": mean(labelled, "expected_terms_at_1"),
        "mrr": mean(positive, "reciprocal_rank"),
    }
    for k in cutoffs(limit):
        for metric in ("hit", "recall", "coverage"):
            key = f"{metric}_at_{k}"
            report[key] = mean(positive, key)
        report[f"mrr_at_{k}"] = mean(positive, f"reciprocal_rank_at_{k}")
        report[f"excerpt_terms_at_{k}"] = mean(labelled, f"excerpt_terms_at_{k}")
    return report


def release_dataset(rows: list[dict], limit: int, mode: str) -> dict[str, Any]:
    """Preserve the first-hit and full-page thresholds for each release run."""
    run = summarize(rows, limit)
    controls = run["no_answer"]
    run["mode"] = mode
    run["passed"] = (
        bool(rows)
        and controls["abstentions"] == controls["case_count"]
        and (not run["term_case_count"] or run["expected_terms_at_1"] == 1.0)
        and (not run["answerable_count"] or (
            run["hit_at_1"] == run[f"hit_at_{limit}"] == run["mrr"] == 1.0
        ))
    )
    return run


def release_report(datasets: list[dict]) -> dict[str, Any]:
    """Report the complete first run once. Every run must meet the original hit gate."""
    report = {key: value for key, value in datasets[0].items() if key != "mode"}
    report["datasets"] = datasets
    report["passed"] = all(run["passed"] for run in datasets)
    return report
