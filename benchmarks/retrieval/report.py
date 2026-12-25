"""Verify public measurement rows and reproduce the report without running a search engine."""
from __future__ import annotations

from collections import defaultdict
import gzip
from hashlib import sha256
import itertools
import json
import math
from pathlib import Path
import re

from .metrics import CHARACTERS, DRAWS, K, SEED, aggregate, compare, movement, percentile, summarize, timed
from .client import ENGINES
from .protocol import INDEX_FIELDS, validate_manifest, validate_public


WORKLOAD = ("protocol", "suite", "snapshot_sha256", "case_digest", "query_sha256", "repetitions",
            "questions", "settings", "corpus_manifest_sha256", "external_sha256", "shared_sessions")
LABELS = ("id", "topic", "category", "domain", "language", "period", "expected", "note_length", "evidence_position")
ROW_FIELDS = set(LABELS) | {"engine", "rep", "ranks", "evidence_ranks", "characters",
                           "latency_ms", "error", "truncated"}
# The first v1 runner at 383c555 wrote different pass and resource descriptions.
ORIGINAL_V1_HARNESS = "fd48eb87dc64e3e8d17206e78f3c6c54d71681cf505758e4266cb198ac873364"


def case_digest(rows):
    labels = [[row[k] for k in LABELS] for row in sorted(rows, key=lambda x: x["id"])]
    return sha256(json.dumps(labels, separators=(",", ":")).encode()).hexdigest()


def support_topics(rows, shared):
    """Join primary families connected through identical supporting dialogue."""
    if not isinstance(shared, list):
        raise ValueError("missing session groups")
    available = {r["id"]: len(r["expected"]) for r in rows if r["expected"]}
    topics = {r["id"]: r["topic"] for r in rows if r["expected"]}
    for members in shared:
        if (not isinstance(members, list) or len(members) < 2
                or not all(isinstance(q, str) and available.get(q, 0) > 0 for q in members)
                or len(members) != len(set(members))):
            raise ValueError("invalid shared session")
        for q in members:
            available[q] -= 1
        joined = {topics[q] for q in members}
        label = min(joined)
        # At most 470 positives. Relabel the entire connected component,
        # including earlier links and any other members of a family.
        topics = {q: label if t in joined else t for q, t in topics.items()}
    return topics


def by_support(left, right, links):
    labels = support_topics(left, links)

    def grouped(sample):
        return [dict(r, topic=labels.get(r["id"], r["topic"])) for r in sample]

    return compare(grouped(left), grouped(right))


def validate_rows(meta, rows):
    """Check pairing, denominators and budgets before reporting any scores."""
    settings = meta["settings"]
    external = meta["suite"] == "longmemeval"
    if (settings["k"] != K or settings["characters_per_rank"] != CHARACTERS
            or settings["query_style"] not in ("natural", "keywords")
            or (external and (meta["repetitions"] != 1 or settings["query_style"] != "natural"))
            or type(meta["questions"]) is not int or meta["questions"] < 1
            or type(meta["repetitions"]) is not int or not 1 <= meta["repetitions"] <= 10
            or len(set(meta["engines"])) != len(meta["engines"]) or not set(meta["engines"]).issubset(ENGINES)):
        raise ValueError("invalid run settings")
    by_cell = defaultdict(list)
    for row in rows:
        if set(row) != ROW_FIELDS:
            raise ValueError("unexpected row fields")
        if (not isinstance(row["ranks"], list) or not isinstance(row["expected"], list)
                or type(row["characters"]) is not int or not 0 <= row["characters"] <= len(row["ranks"]) * CHARACTERS
                or type(row["latency_ms"]) not in (int, float)
                or not math.isfinite(row["latency_ms"]) or row["latency_ms"] < 0
                or type(row["rep"]) is not int or type(row["truncated"]) is not bool
                or (row["error"] not in ("", "degraded") and row["ranks"])
                or row["error"] not in ("", "degraded", "invalid", "failed", "unavailable", "timeout")):
            raise ValueError("invalid observation")
        ranks = row["ranks"]
        if (len(ranks) > K or row["expected"] != sorted(set(row["expected"]))
                or any(not re.fullmatch(r"wiki/[0-9a-f]{16}\.md", path) for path in ranks + row["expected"])):
            raise ValueError("invalid ranked paths")
        evidence = row["evidence_ranks"]
        if (evidence is not None) != (bool(row["expected"]) and not external):
            raise ValueError("incorrect evidence denominator")
        if evidence is not None:
            if (not isinstance(evidence, list) or any(type(i) is not int or i < 1 or i > len(ranks) for i in evidence)
                    or row["characters"] < len(evidence) or sorted(evidence) != evidence):
                raise ValueError("invalid evidence rank")
            found = {ranks[i - 1] for i in evidence}
            if len(found) != len(evidence) or not found.issubset(row["expected"]):
                raise ValueError("evidence credited twice or to the wrong document")
        by_cell[row["engine"], row["rep"]].append(row)
    expected = set(itertools.product(meta["engines"], range(meta["repetitions"])))
    if set(by_cell) != expected or not expected:
        raise ValueError("missing engine or repetition")
    for group in by_cell.values():
        if (len(group) != meta["questions"] or len({r["id"] for r in group}) != len(group)
                or case_digest(group) != meta["case_digest"]):
            raise ValueError("question set changed")
    if external:
        support_topics(rows, meta.get("shared_sessions"))
    elif "shared_sessions" in meta:
        raise ValueError("session links only apply to external histories")


def load_run(directory):
    root = Path(directory)
    meta = json.loads((root / "manifest.json").read_bytes())
    validate_manifest(meta)
    data = read_rows(root)
    if sha256(data).hexdigest() != meta["rows_sha256"]:
        raise ValueError("changed rows")
    rows = [json.loads(line) for line in data.splitlines()]
    validate_rows(meta, rows)
    return meta, rows


def read_rows(root):
    plain = root / "rows.jsonl"
    packed = root / "rows.jsonl.gz"
    if plain.is_file() == packed.is_file():
        raise ValueError("expected exactly one set of rows")
    # The largest supported run has 18,000 observations. Limit uncompressed
    # input as well as checking the digest on the original JSON Lines bytes.
    limit = 16 * 1024 * 1024
    with (plain.open("rb") if plain.is_file() else gzip.open(packed, "rb")) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("oversized result file")
    return data


def same_results(left, right):
    """Smoke runs must reproduce every measurement except the elapsed time."""
    def without_times(items):
        return [{k: v for k, v in row.items() if k != "latency_ms"} for row in items]
    return without_times(left) == without_times(right)


def same_workload(old, new):
    return all(old.get(k) == new.get(k) for k in WORKLOAD)


def repeat_count(previous, current):
    first, left = load_run(previous)
    second, right = load_run(current)
    if (not same_workload(first, second)
            or first["engines"] != second["engines"] or first["environment"] != second["environment"]
            or any(first["costs"][e][k] != second["costs"][e][k] for e in first["engines"] for k in INDEX_FIELDS)
            or not same_results(left, right)):
        raise ValueError("inconsistent repeat")
    return len(left)


def verified_output(root, meta, rows):
    data = summary(meta, rows)
    table = render(meta, rows, data).encode()
    stored = (root / "report.md").read_bytes()
    matches = stored == table
    if not matches and meta["environment"]["harness_sha256"] == ORIGINAL_V1_HARNESS:
        # Accept the exact old rendering, never an edited table. Re-export
        # with today's wording while keeping the measurement metadata intact.
        matches = stored == render(meta, rows, data, original_wording=True).encode()
    if not matches or data != json.loads((root / "summary.json").read_bytes()):
        raise ValueError("the report or summary differs from the recorded observations")
    return data, table


def verify(directory):
    verified_output(Path(directory), *load_run(directory))


def archive(directory, destination):
    """Make a compact, reproducible copy. Only the four report files travel."""
    root = Path(directory)
    meta, rows = load_run(root)
    validate_public(meta, rows)
    # Publish only the parsed records. Do not copy unchecked file contents
    # or read the inputs again between verification and export.
    raw = b"".join((json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n").encode() for row in rows)
    if sha256(raw).hexdigest() != meta["rows_sha256"]:
        raise ValueError("rows must use the runner's canonical encoding")
    data, table = verified_output(root, meta, rows)
    destination.mkdir(mode=0o700)
    for filename, value in (("manifest.json", meta), ("summary.json", data)):
        (destination / filename).write_text(json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n",
                                            encoding="utf-8")
    (destination / "report.md").write_bytes(table)
    with (destination / "rows.jsonl.gz").open("xb") as target:
        with gzip.GzipFile(fileobj=target, mode="wb", filename="", mtime=0) as compressed:
            compressed.write(raw)
    verify(destination)


def summary(meta, rows):
    validate_rows(meta, rows)
    groups = {name: [r for r in rows if r["engine"] == name] for name in meta["engines"]}
    pairs = {f"{a} minus {b}": (groups[a], groups[b]) for a, b in itertools.combinations(groups, 2)}
    result = {
        "engines": {name: summarize(items) for name, items in groups.items()},
        "paired": {key: compare(*pair) for key, pair in pairs.items()},
    }
    if meta["suite"] == "longmemeval":
        for name, items in groups.items():
            other = [r for r in items if r["expected"] and r["category"] != "temporal-reasoning"]
            if other:
                result["engines"][name]["other_positives"] = aggregate(other)
    if meta.get("shared_sessions"):
        result["paired_by_support"] = {key: by_support(*pair, meta["shared_sessions"])
                                       for key, pair in pairs.items()}
    return result


def baseline(previous, current, engine="second"):
    """Pair two revisions without pooling machines or mixing workloads."""
    old, old_rows = load_run(previous)
    new, new_rows = load_run(current)
    if not same_workload(old, new):
        raise ValueError("comparison requires the same snapshot, labels, budget and repetitions")
    left = [r for r in new_rows if r["engine"] == engine]
    right = [r for r in old_rows if r["engine"] == engine]
    differences = compare(left, right)
    if new.get("shared_sessions"):
        differences["by_support"] = by_support(left, right, new["shared_sessions"])
    differences.update(movement(right, left))
    differences["latency_delta_ms"] = None
    fields = ("cpu", "cores", "os", "kernel", "platform", "python", "ram_mib")
    if (old["engines"] == new["engines"] and len(timed(left)) == len(timed(right)) == len(left)
            and all(old["environment"][k] and old["environment"][k] == new["environment"][k] for k in fields)):
        differences["latency_delta_ms"] = {
            label: round(percentile([r["latency_ms"] for r in left], p)
                         - percentile([r["latency_ms"] for r in right], p), 4)
            for label, p in (("p50", .5), ("p95", .95))
        }
    return differences


def fmt(value):
    return "—" if value is None else f"{value:.3f}"


def command(meta):
    """Record the effective invocation without any local installation or data path."""
    line = (f".venv/bin/python -m benchmarks.retrieval.run --suite {meta['suite']} "
            f"--style {meta['settings']['query_style']} --repeats {meta['repetitions']} "
            f"--engines {' '.join(meta['engines'])}")
    if set(meta["engines"]) - {"second"}:
        line += ' --tools "$TOOLS"'
    if meta["suite"] == "longmemeval":
        line += ' --source "$SOURCE"'
    return line + ' --out "$OUTPUT"'


def render(meta, rows, report=None, *, original_wording=False):
    report = summary(meta, rows) if report is None else report
    passes = "pass" if meta["repetitions"] == 1 and not original_wording else "passes"
    lines = [
        f"# Retrieval measurements · {meta['suite']} · {meta['settings']['query_style']}",
        "",
        f"{meta['questions']} distinct questions, {meta['repetitions']} measured {passes} per engine. "
        f"Each request permits {K} ranked results and {K * CHARACTERS:,} characters.",
        "",
        "Scores measure retrieved sources. A negative counts any returned result as a false positive. "
        "Errors stay in the denominator. An empty response during a failure is inconclusive.",
        "",
        "| Engine | Slice | Questions | Attempts | Hit@1 | Recall@5 | All@5 | nDCG@5 | MRR@5 | Quotes@5 | p50 ms | p95 ms | Errors |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, data in report["engines"].items():
        lengths = [(f"{key} pages", part) for key, part in data["note_length"].items()]
        positions = [(f"{key} evidence", part) for key, part in data["evidence_position"].items()]
        extra = [("Other positives", data["other_positives"])] if "other_positives" in data else []
        for label, scores in [("Overall", data["overall"]), *data["category"].items(), *extra, *lengths, *positions]:
            values = [fmt(scores[key]) for key in ("hit_at_1", "recall_at_5", "coverage_at_5", "ndcg_at_5",
                                                  "mrr_at_5", "excerpt_coverage_at_5", "p50_ms", "p95_ms")]
            lines.append(f"| {name} | {label} | {scores['questions']} | {scores['attempts']} | " + " | ".join(values)
                         + f" | {scores['errors']} |")
    first = next(iter(report["engines"].values()))["overall"]
    if meta["suite"] == "longmemeval":
        lines.extend(["", "The retriever receives only the question. The as-of date stays with the reader. "
                      "The Other positives row groups answerable cases outside the temporal-reasoning category. "
                      "Some can still contain relative dates."])
    if meta["suite"] in ("held-out", "development"):
        lines.extend(["", "Long pages exceed 400 characters. Early and late evidence split answerable questions "
                      "on long pages. Late means at least one required quote starts after the first 400 characters."])
    lines.extend(["", "Latency includes attempted calls and timeouts. Skipped requests stay in the quality counts.",
                  "", f"Ranking scores use {first['positives']} answerable questions. "
                  f"{first['unreachable_at_5']} require more than five sources. "
                  "All@5 requires all relevant documents. Quotes@5 requires the annotated text from every "
                  "relevant document in the returned passages. A dash marks an unavailable measure.",
                  "", "## Negative controls", "",
                  "| Engine | Questions | Requests | False positives | Empty | Inconclusive |",
                  "|---|---:|---:|---:|---:|---:|"])
    for name, data in report["engines"].items():
        scores = data["overall"]
        n = scores["no_answer"]
        lines.append(f"| {name} | {scores['negatives']} | {n['case_count']} | {n['false_positives']} | "
                     f"{n['abstentions']} | {n['inconclusive']} |")
    lines.extend(["", "Counts include all measured passes. No generated answers were graded.", ""])
    if report["paired"]:
        lines.extend(["## Paired differences in All@5", "",
                      f"95% percentile intervals resample whole topics or question families {DRAWS:,} times "
                      f"with seed {SEED}. Repeated measurements of a question travel together. "
                      "These intervals describe variation across this workload. They omit annotation and model uncertainty.",
                      ""])
        for name in ("paired", "paired_by_support"):
            if name not in report:
                continue
            if name == "paired_by_support":
                lines.extend(["### Sensitivity to shared session text", "",
                              "Join families linked by identical supporting dialogue after removing the "
                              "date heading. Shared distractors can still correlate results.", ""])
            for pair, result in report[name].items():
                d = result["coverage_at_5"]
                ci = d["ci95"]
                interval = "unavailable" if ci is None else f"[{fmt(ci[0])}, {fmt(ci[1])}]"
                lines.append(f"- {pair} {fmt(d['delta'])}, interval {interval}, {result['clusters']} groups")
            lines.append("")
    if meta["suite"] == "longmemeval":
        costs = ("Each question uses a fresh process, directory and index. "
                 "Latency measures the first search on that index. ")
        costs += ("Setup values are medians across histories." if original_wording else
                  "Startup, indexing and auxiliary storage are medians across histories. "
                  "Peak memory is the maximum across histories.")
    else:
        costs = ("Warm queries follow a process restart, one timed cold probe and a negative control. "
                 "The OS page cache stays warm. The edit probe includes an explicit rescan.")
    lines.extend(["## Costs", "", costs,
                  "", "| Engine | Start ms | Index ms | Restart ms | Cold probe ms | p50 ms | p95 ms | "
                  "Edit ms | Peak MiB | Auxiliary MiB |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
    for name, data in report["engines"].items():
        cost = meta["costs"][name]
        stats = data["overall"]
        vals = [cost.get(k) for k in ("startup_ms", "index_ms", "restart_ms", "cold_ms")]
        vals += [stats["p50_ms"], stats["p95_ms"], cost.get("edit_ms"),
                 cost["peak_kib"] / 1024 if cost["peak_kib"] else None, cost["auxiliary_bytes"] / 1048576]
        lines.append(f"| {name} | " + " | ".join(map(fmt, vals)) + " |")
    lines.extend(["", "All engines use local stdio and clean application homes. Peak memory covers the worker. "
                  "Auxiliary storage excludes the Markdown input and dependencies. See the manifest for environment, "
                  "versions and digests. See the JSON summary for all cutoffs and breakdowns.", ""])
    lines.extend(["## Reproduce this run", "",
                  "Use the revision from the manifest in the offline environment described in the runbook. "
                  "Set OUTPUT to a new directory outside the checkout. For peer runs set TOOLS to the installed "
                  "libraries. For LongMemEval-S set SOURCE to the pinned file.", "",
                  "```sh", command(meta), "```", ""])
    return "\n".join(lines)


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--baseline", type=Path, help="compare the Second Brain revision to this earlier run")
    actions.add_argument("--verify", action="store_true", help="recompute and check the report and summary")
    actions.add_argument("--archive", type=Path, help="pack an audited run in a new folder")
    actions.add_argument("--repeat-of", type=Path, help="check exact results ignoring latency")
    args = parser.parse_args()
    try:
        if args.baseline:
            print(json.dumps(baseline(args.baseline, args.run), sort_keys=True, indent=2))
        elif args.verify:
            verify(args.run)
            print("All scores and the report match the recorded observations.")
        elif args.archive:
            archive(args.run, args.archive)
        elif args.repeat_of:
            count = repeat_count(args.repeat_of, args.run)
            print(f"All {count} observations matched except for timing.")
        else:
            print(render(*load_run(args.run)), end="")
    except (OSError, ValueError, TypeError, KeyError, EOFError):
        parser.error("Check the run files, settings and paired observations.")


if __name__ == "__main__":
    main()
