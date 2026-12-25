"""Compare frozen recall excerpts by question, with repeated passes kept together."""
import csv
from pathlib import Path
import unittest

from benchmarks.retrieval import report


RESULTS = Path(__file__).resolve().parents[1] / "benchmarks/retrieval/results"
BASELINE = RESULTS / "baseline-1"
CURRENT = RESULTS / "excerpts-1"
REVISION = "0df13ad6bea8a457152229348112fc8df94045ec"
# All sources, all quotes before, original gaps, recovered, new losses, all quotes after.
COUNTS = {"held-out": (414, 373, 41, 31, 2, 402), "keywords": (265, 241, 24, 19, 2, 258)}
# Original gaps, recovered, still incomplete, new losses, complete before and after.
CATEGORIES = {
    "exact": (10, 8, 2, 0, 90, 98),
    "paraphrase": (7, 5, 2, 0, 68, 73),
    "multilingual": (4, 1, 3, 1, 58, 58),
    "multi_page": (13, 10, 3, 1, 76, 85),
    "superseded": (7, 7, 0, 0, 81, 88),
}
INTERVALS = {"held-out": [0.032, 0.086], "keywords": [0.016, 0.054]}


def _questions(root):
    _, rows = report.load_run(root)
    return {r["id"]: r for r in rows if r["engine"] == "second" and r["rep"] == 0 and r["expected"]}


def _complete(items):
    pages = {i for i, row in items.items() if set(row["expected"]) <= set(row["ranks"])}
    quotes = {i for i in pages if len(items[i]["evidence_ranks"]) == len(items[i]["expected"])}
    return pages, quotes


class ExcerptComparisonTests(unittest.TestCase):
    def test_five_reports_match_the_workloads_and_all_original_rankings(self):
        environment = None
        for name in ("smoke-a", "smoke-b", "held-out", "keywords", "longmemeval"):
            with self.subTest(run=name):
                path = CURRENT / name
                old, before = report.load_run(BASELINE / name)
                new, after = report.load_run(path)
                self.assertEqual({p.name for p in path.iterdir()},
                                 {"manifest.json", "summary.json", "report.md", "rows.jsonl.gz"})
                report.validate_public(new, after)
                report.verified_output(path, new, after)
                self.assertTrue(report.same_workload(old, new))
                self.assertEqual(old["engines"], new["engines"])
                if environment is None:
                    environment = new["environment"]
                    self.assertEqual(environment["revision"], REVISION)
                    self.assertEqual(environment["peer_install"], old["environment"]["peer_install"])
                self.assertEqual(new["environment"], environment)
                for engine in new["engines"]:
                    for key in report.INDEX_FIELDS:
                        self.assertEqual(old["costs"][engine][key], new["costs"][engine][key])
                original = {(r["engine"], r["id"], r["rep"]): r for r in before}
                first = {}
                for row in after:
                    engine, qid = row["engine"], row["id"]
                    other = original.pop((engine, qid, row["rep"]))
                    self.assertFalse(other["error"] or row["error"])
                    self.assertEqual(row["ranks"], other["ranks"])
                    self.assertLessEqual(row["characters"], other["characters"])
                    outcome = (row["ranks"], other["evidence_ranks"], row["evidence_ranks"])
                    self.assertEqual(outcome, first.setdefault((engine, qid), outcome))
                    if engine != "second":
                        self.assertEqual(dict(row, latency_ms=0), dict(other, latency_ms=0))
                self.assertEqual(len(original), 0)
        self.assertEqual(report.repeat_count(CURRENT / "smoke-a", CURRENT / "smoke-b"), 450)

    def test_original_gaps_and_new_losses_are_counted_separately(self):
        for name, expected in COUNTS.items():
            with self.subTest(run=name):
                before = _questions(BASELINE / name)
                after = _questions(CURRENT / name)
                self.assertEqual(len(before), 500)
                self.assertEqual(before.keys(), after.keys())
                pages, quotes = _complete(before)
                new_pages, new_quotes = _complete(after)
                self.assertEqual(pages, new_pages)
                gaps = pages - quotes
                recovered = gaps & new_quotes
                lost = quotes - new_quotes
                self.assertEqual((len(pages), len(quotes), len(gaps), len(recovered),
                                  len(lost), len(new_quotes)), expected)
                delta = report.baseline(BASELINE / name, CURRENT / name)
                self.assertEqual(delta["excerpt_recoveries"], sorted(recovered))
                improvement = delta["excerpt_coverage_at_5"]
                self.assertEqual(improvement["ci95"], INTERVALS[name])
                self.assertAlmostEqual(improvement["delta"], (len(recovered) - len(lost)) / len(before))
                self.assertEqual(delta["new_excerpt_misses"], sorted(lost))
                if name == "held-out":
                    self.assertTrue(all(before[q]["evidence_position"] == "late" for q in gaps))
                    self.assertTrue(all(before[q]["evidence_position"] == "early" for q in lost))
                    for category, counts in CATEGORIES.items():
                        group = {q for q, row in before.items() if row["category"] == category}
                        self.assertEqual(len(group), 100)
                        measured = (gaps, recovered, gaps - recovered, lost, quotes, new_quotes)
                        self.assertEqual(tuple(len(group & ids) for ids in measured), counts, category)
                    self.assertEqual(len({before[q]["topic"] for q in recovered}), 18)
                    self.assertEqual(lost, {"q-3d8a0d78b65dcab9", "q-c6424b9a5c86fd09"})
                    self._check_cases(before, after, gaps, recovered, lost)

    def _check_cases(self, before, after, gaps, recovered, lost):
        # List the original gaps even when only one of two passages was recovered.
        expected = []
        for q in gaps | lost:
            row = before[q]
            outcome = "recovered" if q in recovered else "still_missing"
            if q in lost:
                outcome = "regressed"
            expected.append([
                q, row["category"], row["evidence_position"], str(len(row["expected"])),
                str(len(row["evidence_ranks"])), str(len(after[q]["evidence_ranks"])), outcome,
            ])
        with (CURRENT / "cases.csv").open(encoding="ascii", newline="") as stream:
            records = csv.reader(stream)
            self.assertEqual(next(records), [
                "id", "category", "evidence_position", "required_quotes",
                "quotes_before", "quotes_after", "outcome",
            ])
            self.assertCountEqual(records, expected)
