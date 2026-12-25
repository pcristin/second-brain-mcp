"""Rebuild published comparisons offline from the checked-in, text-free measurements."""
from hashlib import sha256
import json
from pathlib import Path
import unittest

from benchmarks.retrieval import report, run
from scripts.longmemeval_corpus import SHA256


RESULTS = Path(__file__).resolve().parents[1] / "benchmarks/retrieval/results/baseline-1"


class PublishedMeasurementsTests(unittest.TestCase):
    def test_every_report_rebuilds_on_the_same_engine_and_host_settings(self):
        runs = (
            ("smoke-a", "smoke", "natural", 30, 5),
            ("smoke-b", "smoke", "natural", 30, 5),
            ("held-out", "held-out", "natural", 600, 5),
            ("keywords", "held-out", "keywords", 600, 5),
            ("longmemeval", "longmemeval", "natural", 500, 1),
        )
        environment = None
        for name, suite, style, questions, passes in runs:
            with self.subTest(run=name):
                path = RESULTS / name
                self.assertEqual({p.name for p in path.iterdir()},
                                 {"manifest.json", "summary.json", "rows.jsonl.gz", "report.md"})
                metadata, rows = report.load_run(path)
                report.validate_public(metadata, rows)
                # The verifier also accepts the original runner's two older
                # descriptions. Published tables must use the current wording.
                _, canonical = report.verified_output(path, metadata, rows)
                self.assertEqual((path / "report.md").read_bytes(), canonical)
                self.assertEqual(metadata["suite"], suite)
                self.assertEqual(metadata["settings"]["query_style"], style)
                self.assertEqual(metadata["settings"]["model_calls"], 0)
                self.assertEqual(metadata["engines"], ["second", "basic", "qmd"])
                self.assertEqual((metadata["questions"], metadata["repetitions"]), (questions, passes))
                self.assertEqual(len(rows), 3 * questions * passes)
                if environment is None:
                    environment = metadata["environment"]
                    self.assertIs(environment["dirty"], False)
                    self.assertEqual(environment["revision"], "383c5555ebd5e95f0392ac58c75cba7b62687922")
                self.assertEqual(metadata["environment"], environment)

    def test_two_fresh_smoke_runs_reproduce_ranks_and_evidence_matches(self):
        self.assertEqual(report.repeat_count(RESULTS / "smoke-a", RESULTS / "smoke-b"), 450)

    def test_headline_counts_hold_for_distinct_questions(self):
        # The article counts each question once. Check that later passes agree
        # and recompute these counts from the native ranks, independent of rounding.
        # Each tuple gives any source, all sources, all quotes and negative returns.
        counts = {
            "held-out": {"second": (425, 414, 373, 100), "basic": (344, 341, 308, 98),
                         "qmd": (0, 0, 0, 0)},
            "keywords": {"second": (303, 265, 241, 100), "basic": (144, 127, 115, 26),
                         "qmd": (160, 139, 133, 33)},
            "longmemeval": {"second": (452, 384, None, 30), "basic": (432, 345, None, 28),
                            "qmd": (71, 38, None, 2)},
        }
        for name, engines in counts.items():
            metadata, rows = report.load_run(RESULTS / name)
            for engine, expected in engines.items():
                with self.subTest(run=name, engine=engine):
                    first = {}
                    for row in rows:
                        if row["engine"] != engine:
                            continue
                        self.assertFalse(row["error"])
                        previous = first.setdefault(row["id"], row)
                        self.assertEqual(row["ranks"], previous["ranks"])
                        self.assertEqual(row["evidence_ranks"], previous["evidence_ranks"])
                    self.assertEqual(len(first), metadata["questions"])
                    positives = [r for r in first.values() if r["expected"]]
                    hits = [r for r in positives if set(r["expected"]).intersection(r["ranks"])]
                    full = [r for r in hits if set(r["expected"]).issubset(r["ranks"])]
                    quotes = None
                    if name != "longmemeval":
                        quotes = sum(len(r["evidence_ranks"]) == len(r["expected"]) for r in full)
                    negatives = sum(bool(r["ranks"]) for r in first.values() if not r["expected"])
                    self.assertEqual((len(hits), len(full), quotes, negatives), expected)

    def test_markdown_inputs_match_frozen_questions_and_evidence(self):
        for name in ("smoke-a", "smoke-b", "held-out", "keywords"):
            with self.subTest(run=name):
                meta, _ = report.load_run(RESULTS / name)
                docs, questions, digests = run.dataset(meta["suite"])
                for key, value in digests.items():
                    self.assertEqual(meta[key], value)
                for engine, cost in meta["costs"].items():
                    pairs = []
                    for path, content in sorted(docs.items()):
                        if engine == "basic":
                            content = content.decode().strip().encode()
                        pairs.append([path, sha256(content).hexdigest()])
                    expected = sha256(json.dumps(pairs, separators=(",", ":")).encode()).hexdigest()
                    self.assertEqual(cost["index_sha256"], expected)
                counts = run.frequencies(docs.values()) if name == "keywords" else None
                labels = []
                queries = sha256()
                for case in questions:
                    labels.append({**dict.fromkeys(report.LABELS), **case, "expected": sorted(case["expected_paths"])})
                    if counts is not None:
                        case = dict(case, query=run.keyword_query(case["query"], counts))
                    run.add_query(queries, case)
                self.assertEqual(meta["case_digest"], report.case_digest(labels))
                self.assertEqual(meta["query_sha256"], queries.hexdigest())

    def test_archived_external_metadata_matches_pinned_digests_and_counts(self):
        # Offline check of the recorded values only. Recomputing the conversion
        # requires the separate pinned download described in the study design.
        meta, rows = report.load_run(RESULTS / "longmemeval")
        self.assertEqual(meta["external_sha256"], SHA256)
        for name, cost in meta["costs"].items():
            expected = ("4fec481f16b50b6c305de41b811b222ab3dcff753582726c2c93de925a265736"
                        if name == "basic" else
                        "b54082f9558e3b032ad120c249c60b5202caf688427cd57a2c631c7e5c4dc20f")
            self.assertEqual(cost["index_sha256"], expected)
        self.assertEqual(meta["snapshot_sha256"],
                         "0b7fa2f6131142aaab07dc5337ff7e65d702b0e8fe011e9b6d93077bc06a83b0")
        self.assertEqual(meta["query_sha256"],
                         "43a0aad02e223af6a5ff88ec5b2c5c4ebc66c4dd0565e996e60ccbe37a541f16")
        self.assertEqual(meta["case_digest"],
                         "b68aaca8418f177a8b70e4bcdd51a6cee389574eb5d9699dc3c00b942b45f5c0")
        shared = meta["shared_sessions"]
        self.assertEqual(sha256(json.dumps(shared, separators=(",", ":")).encode()).hexdigest(),
                         "0fedb9595d084f0eebc961091833e89a11300716acc0b3fb95e811b68504273d")
        self.assertEqual(len(shared), 31)
        self.assertEqual(len(set(report.support_topics(rows, shared).values())), 452)
        self.assertEqual(len({r["topic"] for r in rows}), 471)
        self.assertEqual(len({r["id"] for r in rows if not r["expected"]}), 30)
        self.assertEqual(len({r["id"] for r in rows if len(r["expected"]) > 5}), 3)
        self.assertTrue(all(r["evidence_ranks"] is None for r in rows))
