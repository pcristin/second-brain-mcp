"""Ranking metrics and paired, topic-level uncertainty for frozen benchmark rows."""
from __future__ import annotations

from collections import defaultdict
import math
from pathlib import Path
import random
from statistics import fmean

from scripts.build_retrieval_corpus import EXCERPT_SIZE
from scripts.retrieval_metrics import phrase_pattern, score_case, summarize as retrieval_summary


K = 5
CHARACTERS = EXCERPT_SIZE  # per rank, at most 2,000 across the response
SEED = 2837
DRAWS = 2000
COMPARISONS = ("coverage_at_5", "recall_at_5", "hit_at_1", "ndcg_at_5", "reciprocal_rank_at_5")


def score(case, engine, rep, latency_ms, hits, *, error=""):
    """Retain rank IDs, costs and evidence matches. Discard questions and all text."""
    if error not in ("", "degraded", "timeout", "invalid", "failed", "unavailable"):
        raise ValueError("unknown adapter error")
    if not math.isfinite(latency_ms) or latency_ms < 0:
        raise ValueError("invalid client latency")
    ranks = []
    characters = 0
    truncated = len(hits) > K
    evidence = {f"wiki/{s['document_id']}.md": phrase_pattern(s["quote"], case_sensitive=True)
                for s in case.get("evidence", [])}
    found = {}
    for rank, hit in enumerate(hits[:K], 1):
        path = hit["path"]
        ranks.append(path)
        left = CHARACTERS
        truncated |= hit.get("truncated", False)
        for passage in hit["passages"]:
            shown = passage[:left]
            left -= len(shown)
            characters += len(shown)
            truncated |= len(shown) < len(passage)
            if path in evidence and evidence[path].search(" ".join(shown.split())):
                found.setdefault(path, rank)
    if evidence and set(case["expected_paths"]) != set(evidence):
        raise ValueError("incomplete evidence labels")
    return {
        "engine": engine, "rep": rep, "id": case["id"], "topic": case["topic"],
        "category": case["category"], "language": case.get("language"), "period": case.get("period"),
        "note_length": case.get("note_length"), "evidence_position": case.get("evidence_position"),
        "domain": case.get("domain"), "expected": sorted(case["expected_paths"]),
        "ranks": ranks, "evidence_ranks": sorted(found.values()) if evidence else None,
        "latency_ms": round(latency_ms, 4), "characters": characters,
        "truncated": truncated, "error": error,
    }


def _metrics(row):
    # Use the same score definitions as the release checks. There is no
    # page access here. Supporting text was measured inside the budget.
    case = {"id": row["id"], "query": "", "expected_paths": row["expected"]}
    hits = [{"path": p} for p in row["ranks"]]
    result = score_case(Path(), case, hits, K, degraded=bool(row["error"]))
    if row["expected"]:
        relevant = set(row["expected"])
        for k in (1, 3, 5):
            remaining = relevant.copy()
            gain = 0.0
            for rank, path in enumerate(row["ranks"][:k], 1):
                if path in remaining:
                    gain += 1 / math.log2(rank + 1)
                    remaining.remove(path)
            ideal = sum(1 / math.log2(i + 2) for i in range(min(k, len(relevant))))
            result[f"ndcg_at_{k}"] = gain / ideal
            if row["evidence_ranks"] is not None:
                count = sum(position <= k for position in row["evidence_ranks"])
                result[f"excerpt_coverage_at_{k}"] = count == len(relevant)
    return result


def percentile(values, fraction):
    """Nearest rank, including timed-out and failed requests at observed wall time."""
    ordered = sorted(values)
    return ordered[math.ceil(len(ordered) * fraction) - 1] if ordered else None


def timed(rows):
    """Unavailable requests never reached a live worker."""
    return [r["latency_ms"] for r in rows if r["error"] != "unavailable"]


def aggregate(rows):
    scores = [_metrics(row) for row in rows]
    metrics = retrieval_summary(scores, K)
    for key in ("cases", "case_count", "term_case_count", "expected_terms_at_1", "schema_version"):
        del metrics[key]
    metrics["positive_requests"] = metrics.pop("answerable_count")
    for k in (1, 3, 5):
        del metrics[f"excerpt_terms_at_{k}"]
        positive = [m[f"ndcg_at_{k}"] for m in scores if m["expected_paths"]]
        metrics[f"ndcg_at_{k}"] = fmean(positive) if positive else None
        field = f"excerpt_coverage_at_{k}"
        visible = [m[field] for m in scores if field in m]
        metrics[field] = fmean(visible) if visible else None
    times = timed(rows)
    metrics.update(
        observations=len(rows), questions=len({row["id"] for row in rows}),
        topics=len({row["topic"] for row in rows}),
        positives=len({r["id"] for r in rows if r["expected"]}),
        negatives=len({r["id"] for r in rows if not r["expected"]}),
        unreachable_at_5=len({r["id"] for r in rows if len(r["expected"]) > K}),
        errors=sum(bool(r["error"]) for r in rows), timeouts=sum(r["error"] == "timeout" for r in rows),
        duplicates=sum(len(r["ranks"]) != len(set(r["ranks"])) for r in rows),
        truncated=sum(r["truncated"] for r in rows),
        attempts=len(times), p50_ms=percentile(times, .50), p95_ms=percentile(times, .95),
    )
    return metrics


def summarize(rows):
    report = {"overall": aggregate(rows)}
    for field in ("category", "period", "language", "domain", "note_length", "evidence_position"):
        grouped = defaultdict(list)
        for row in rows:
            if row[field] and (field != "language" or row["category"] == "multilingual"):
                grouped[row[field]].append(row)
        report[field] = {key: aggregate(group) for key, group in sorted(grouped.items())}
    return report


def _index(rows):
    pairs = {(row["id"], row["rep"]): row for row in rows}
    if len(pairs) != len(rows) or len({r["engine"] for r in rows}) != 1:
        raise ValueError("expected unique observations from one engine")
    return pairs


def movement(previous, current):
    """Find paired losses and recoveries, comparing counts across all passes on a question."""
    sources, excerpts, abstentions = (defaultdict(int) for _ in range(3))
    for rows, direction in ((previous, -1), (current, 1)):
        for row in rows:
            metrics = _metrics(row)
            key = row["id"]
            if row["expected"]:
                sources[key] += direction * int(metrics["coverage_at_5"])
                if "excerpt_coverage_at_5" in metrics:
                    excerpts[key] += direction * int(metrics["excerpt_coverage_at_5"])
            else:
                abstentions[key] += direction * int(metrics["outcome"] == "abstention")
    out = {}
    for counts, lost, gained in ((sources, "new_misses", "recoveries"),
                                 (excerpts, "new_excerpt_misses", "excerpt_recoveries"),
                                 (abstentions, "lost_abstentions", "new_abstentions")):
        if counts:
            out[lost] = sorted(qid for qid, n in counts.items() if n < 0)
            out[gained] = sorted(qid for qid, n in counts.items() if n > 0)
    return out


def compare(left, right):
    """Left minus right. Resample whole topics including every question and repetition."""
    a, b = _index(left), _index(right)
    if a.keys() != b.keys():
        raise ValueError("missing paired observations")
    evidence = {row["evidence_ranks"] is not None for data in (a, b) for row in data.values() if row["expected"]}
    if len(evidence) > 1:
        raise ValueError("different evidence judgments")
    metrics = COMPARISONS + (("excerpt_coverage_at_5",) if True in evidence else ())
    groups = defaultdict(list)
    for key in sorted(a):
        x, y = a[key], b[key]
        identity = ("topic", "category", "language", "domain", "period", "expected", "note_length", "evidence_position")
        if any(x[f] != y[f] for f in identity):
            raise ValueError("different judgments")
        if x["expected"]:
            mx, my = _metrics(x), _metrics(y)
            groups[x["topic"]].append([mx[m] - my[m] for m in metrics])
    if not groups:
        raise ValueError("no answerable pairs")
    totals = [[sum(column) for column in zip(*group)] for group in groups.values()]
    weights = [len(group) for group in groups.values()]
    n = len(totals)
    # Count all queries with equal weight even if cluster sizes differ.
    result = {"clusters": n}
    rng = random.Random(SEED)
    samples = [[] for _ in metrics]
    if n > 1:
        for _ in range(DRAWS):
            ids = rng.choices(range(n), k=n)
            weight = sum(weights[i] for i in ids)
            for j, column in enumerate(zip(*(totals[i] for i in ids))):
                samples[j].append(sum(column) / weight)
    for j, name in enumerate(metrics):
        delta = sum(row[j] for row in totals) / sum(weights)
        interval = [percentile(samples[j], p) for p in (.025, .975)] if n > 1 else None
        result[name] = {"delta": delta, "ci95": interval}
    return result
