"""No network, cloud clients, external corpora or peer dependencies in CI."""
from pathlib import Path
import math
import tempfile
import unittest

from benchmarks.retrieval.metrics import aggregate, compare, score, summarize


def question(topic="t1", **extra):
    return {
        "id": f"q-{topic}", "topic": topic, "category": "multi_page", "query": "PRIVATE QUESTION",
        "expected_paths": ["wiki/a.md", "wiki/b.md"],
        "evidence": [{"document_id": "a", "quote": "blue cloth"},
                     {"document_id": "b", "quote": "rope"}],
        **extra,
    }


def hits(*ids):
    return [{"path": f"wiki/{key}.md", "passages": ["blue cloth rope"]} for key in ids]


def sample(topic, engine, rep, *keys, **kwargs):
    return score(question(topic), engine, rep, 10.5, hits(*keys), **kwargs)


class MetricTests(unittest.TestCase):
    def test_literal_quotes_require_word_boundaries_and_preserve_case(self):
        for text in ("xblue cloth", "blue clothX", "яblue cloth", "blue cloth2", "Blue cloth"):
            with self.subTest(text=text):
                answer = hits("a", "b")
                answer[0]["passages"] = [text]
                self.assertEqual(score(question(), "second", 0, 1, answer)["evidence_ranks"], [2])
        answer = hits("a", "b")
        answer[0]["passages"] = ["(blue\n   cloth),"]
        self.assertEqual(score(question(), "second", 0, 1, answer)["evidence_ranks"], [1, 2])
        q = question()
        q["evidence"][0]["quote"] = "(blue cloth),"
        self.assertEqual(score(q, "second", 0, 1, answer)["evidence_ranks"], [1, 2])

    def test_passage_position_slices_keep_document_success_distinct_from_visible_evidence(self):
        rows = []
        for topic, length, position in (("t1", "short", None), ("t2", "long", "early"),
                                        ("t3", "long", "late")):
            response = hits("a", "b")
            if position == "late":
                response[-1]["passages"] = ["x"*400 + "rope"]
            q = question(topic, note_length=length, evidence_position=position)
            rows.append(score(q, "second", 0, 2, response))
        slices = summarize(rows)
        self.assertEqual(slices["note_length"]["short"]["questions"], 1)
        self.assertEqual(slices["note_length"]["long"]["coverage_at_5"], 1)
        self.assertEqual(slices["note_length"]["long"]["excerpt_coverage_at_5"], .5)
        self.assertEqual(slices["evidence_position"]["late"]["excerpt_coverage_at_5"], 0)
        self.assertEqual(slices["evidence_position"]["early"]["excerpt_coverage_at_5"], 1)
        improved = [*rows[:2], dict(rows[2], evidence_ranks=[1, 2])]
        paired = compare(improved, rows)
        self.assertEqual(paired["coverage_at_5"]["delta"], 0)
        self.assertAlmostEqual(paired["excerpt_coverage_at_5"]["delta"], 1 / 3)
        no_labels = [dict(row, evidence_ranks=None) for row in rows]
        self.assertNotIn("excerpt_coverage_at_5", compare(no_labels, no_labels))
        with self.assertRaisesRegex(ValueError, "judgments"):
            compare(improved, no_labels)
        with self.assertRaisesRegex(ValueError, "judgments"):
            compare(rows, [*rows[:2],dict(rows[2], evidence_position="early")])

    def test_original_positions_duplicates_and_document_specific_evidence(self):
        answer = hits("c", "a", "a", "b")
        answer[1]["passages"] = ["blue", "cloth"]
        answer[2]["passages"] = ["rope"]
        row = score(question(), "second", 1, 12, answer)
        self.assertEqual(row["ranks"], ["wiki/c.md", "wiki/a.md", "wiki/a.md", "wiki/b.md"])
        self.assertEqual(row["evidence_ranks"], [4])
        metrics = aggregate([row])
        self.assertEqual(metrics["hit_at_1"], 0)
        self.assertEqual(metrics["hit_at_3"], 1)
        self.assertEqual(metrics["recall_at_3"], .5)
        self.assertEqual(metrics["coverage_at_3"], 0)
        self.assertEqual(metrics["coverage_at_5"], 1)
        self.assertEqual(metrics["mrr_at_5"], .5)
        self.assertEqual(metrics["excerpt_coverage_at_5"], 0)
        self.assertAlmostEqual(metrics["ndcg_at_5"], (1/math.log2(3)+1/math.log2(5))/(1+1/math.log2(3)))
        self.assertNotIn("PRIVATE", str(row))
        self.assertNotIn("rope", str(row))

    def test_character_budget_and_rank_budget(self):
        response = hits("a", "b", "c", "d", "e", "a")
        response[0]["passages"] = ["α" * 398, "blue cloth"]
        row = score(question(), "second", 0, 1.1, response)
        self.assertEqual(len(row["ranks"]), 5)
        self.assertTrue(row["truncated"])
        self.assertEqual(row["evidence_ranks"], [2])
        self.assertLessEqual(row["characters"], 2000)
        with self.assertRaises(ValueError):
            score(question(), "second", 0, float("nan"), [])

    def test_errors_and_negative_controls_remain_in_denominators(self):
        rows = [sample("a", "second", 0, "a", "b"), sample("b", "second", 0, error="timeout")]
        for i, (status, ids) in enumerate((("timeout", []), ("degraded", []), ("", []), ("", ["b"]))):
            q = question(f"neg{i}", category="unanswerable", expected_paths=[], evidence=[])
            rows.append(score(q, "second", 0, 1.5, hits(*ids), error=status))
        result = aggregate(rows)
        self.assertEqual(result["coverage_at_5"], .5)
        self.assertEqual(result["errors"], 3)
        self.assertEqual(result["no_answer"], {"case_count": 4, "false_positives": 1,
                                              "abstentions": 1, "inconclusive": 2})
        self.assertIsNone(aggregate(rows[2:])["hit_at_5"])
        self.assertIsNone(aggregate(rows[2:])["excerpt_coverage_at_5"])

    def test_baseline_lists_excerpt_losses_and_lost_clean_abstentions_separately(self):
        from benchmarks.retrieval.metrics import movement
        old = [sample("a", "second", 0, "a", "b"),
               score(question("none", expected_paths=[], evidence=[]), "second", 0, 1, [])]
        current = [dict(old[0], evidence_ranks=[1]), dict(old[1], error="failed")]
        changes = movement(old, current)
        self.assertEqual(changes["new_misses"], [])
        self.assertEqual(changes["new_excerpt_misses"], ["q-a"])
        self.assertEqual(changes["lost_abstentions"], ["q-none"])
        recovered = movement(current, old)
        self.assertEqual(recovered["excerpt_recoveries"], ["q-a"])
        self.assertEqual(recovered["new_abstentions"], ["q-none"])

    def test_unattainable_coverage_and_no_spans(self):
        q = question(expected_paths=list("abcdef"))
        del q["evidence"]
        row = score(q, "second", 0, 1, [{"path": k, "passages": []} for k in "abcde"])
        m = aggregate([row])
        self.assertEqual(m["unreachable_at_5"], 1)
        self.assertEqual(m["recall_at_5"], 5/6)
        self.assertEqual(m["coverage_at_5"], 0)
        self.assertEqual(m["ndcg_at_5"], 1)
        self.assertIsNone(m["excerpt_coverage_at_5"])

    def test_repeated_measurements_are_paired_by_topic_not_counted_as_more_queries(self):
        left, right = [], []
        for rep in range(5):
            for topic in ("t1", "t2", "t3", "t4"):
                left.append(sample(topic, "second", rep, "a", "b"))
                right.append(sample(topic, "basic", rep, "b"))
        self.assertEqual(summarize(left)["overall"]["questions"], 4)
        self.assertEqual(summarize(left)["overall"]["observations"], 20)
        result = compare(left, right[::-1])
        self.assertEqual(result["clusters"], 4)
        self.assertEqual(result["coverage_at_5"]["delta"], 1)
        self.assertEqual(result["coverage_at_5"]["ci95"], [1, 1])
        with self.assertRaises(ValueError):
            compare(left, right[:-1])
        with self.assertRaises(ValueError):
            compare(left, right + [right[-1]])
        right[-1]["expected"] = ["other"]
        with self.assertRaises(ValueError):
            compare(left, right)

    def test_paired_uncertainty_tracks_family_correlations(self):
        left, right = [], []
        for i in range(8):
            t = f"t{i}"
            rows = [sample(t, "second", 0, *(("a", "b") if i < 4 else ())),
                    sample(t, "basic", 0, *(("a", "b") if i >= 4 else ()))]
            for row, dst in zip(rows, (left, right)):
                row["topic"] = "one" if i < 4 else "two"
                dst.append(row)
        d = compare(left, right)
        self.assertEqual(d["clusters"], 2)
        self.assertEqual(d["coverage_at_5"], {"delta": 0, "ci95": [-1, 1]})
        self.assertEqual(compare(right, left), d)


class AdapterTests(unittest.TestCase):
    def test_timeout_partial_line_and_child_failures_are_bounded(self):
        import subprocess
        import sys
        import time
        from benchmarks.retrieval.client import read_message, AdapterError

        for script, code in [('import time;print("{",end="",flush=True);time.sleep(2)', "timeout"),
                             ('print("NOT JSON")', "invalid"), ('raise SystemExit(3)', "failed")]:
            with self.subTest(code), subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE) as proc:
                try:
                    with self.assertRaisesRegex(AdapterError, code):
                        read_message(proc, timeout=.25)
                finally:
                    proc.kill()

    def test_malformed_results_cannot_become_clean_negatives(self):
        from benchmarks.retrieval.client import validate, AdapterError

        corpus = {"wiki/abc.md"}
        for value in ({}, {"hits": [{}]}, {"hits": [{"path": "wiki/abc.md", "passages": "A"}]},
                      {"hits": [{"path": "../unknown.md", "passages": ["irrelevant"]}]},
                      {"hits": [], "degraded": "yes"}):
            with self.subTest(value=value), self.assertRaises(AdapterError):
                validate(value, corpus)
        self.assertEqual(validate({"hits": []}, corpus), ([], ""))
        self.assertEqual(validate({"hits": [], "degraded": True}, corpus), ([], "degraded"))

    def test_client_owns_isolated_copy_and_preserves_frozen_bytes(self):
        from benchmarks.retrieval.client import Client

        corpus = {"wiki/bb00000000000001.md": b"# Example\n\nAzure marker day.\n",
                  "wiki/bb00000000000002.md": b"# Meeting\n\nStation clock.\n"}
        with tempfile.TemporaryDirectory() as tmp:
            with Client("second", Path(tmp), corpus) as client:
                record = client.prepare(restart=True)
                self.assertGreater(record["index_ms"], 0)
                hits, error, elapsed = client.search("Azure marker")
                self.assertEqual(hits[0]["path"], "wiki/bb00000000000001.md")
                self.assertEqual(error, "")
                self.assertGreater(elapsed, 0)
                self.assertGreater(client.edit_probe(), 0)
                self.assertNotIn(b"probe", corpus["wiki/bb00000000000001.md"])
            self.assertIsNone(client.process)

    def test_unsupported_mode_or_invalid_snapshot_fails_before_launch(self):
        from benchmarks.retrieval.client import Client

        with tempfile.TemporaryDirectory() as tmp:
            for engine, docs in (("unsupported", {"wiki/0123456789abcdef.md": b"ok"}),
                                 ("second", {"../bad.md": b"outside"}), ("second", {})):
                with self.subTest(engine=engine), self.assertRaises(ValueError):
                    Client(engine, Path(tmp), docs)


class ProtocolTests(unittest.TestCase):
    def test_input_is_fixed_and_holdout_requires_explicit_choice(self):
        from benchmarks.retrieval.run import dataset, orders
        docs, queries, digest = dataset("smoke")
        self.assertEqual(len(docs), 100)
        self.assertEqual(len(queries), 30)
        self.assertEqual(len(digest["snapshot_sha256"]), 64)
        self.assertEqual({q["split"] for q in queries}, {"development"})
        self.assertTrue(all(name.startswith("wiki/") for name in docs))
        a = list(orders(queries, ("second", "basic", "qmd"), 5))
        self.assertEqual(a, list(orders(queries, ("second", "basic", "qmd"), 5)))
        self.assertEqual(len(a), 150)
        self.assertEqual(len({item[1]["id"] for item in a}), 30)
        self.assertEqual([item[2][0] for item in a[:3]], ["second", "basic", "qmd"])
        self.assertNotEqual([q["id"] for _, q, _ in a[:30]], [q["id"] for _, q, _ in a[30:60]])
        with self.assertRaises(ValueError):
            dataset("anything")

    def test_complete_run_reconstructs_table_and_tampering_is_rejected(self):
        from benchmarks.retrieval.run import run
        from benchmarks.retrieval.report import load_run, render
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "result"
            self.assertTrue(run("smoke", ("second",), out, repeats=1))
            meta, rows = load_run(out)
            self.assertEqual(len(rows), 30)
            self.assertEqual(meta["engines"], ["second"])
            self.assertEqual((out/"report.md").read_text(encoding="utf-8"), render(meta, rows))
            with self.assertRaises(FileExistsError):
                run("smoke", ("second",), out, repeats=1)
            path = out/"rows.jsonl"
            path.write_bytes(path.read_bytes().split(b"\n", 1)[1])
            with self.assertRaises(ValueError):
                load_run(out)

    def test_validation_rejects_dropped_pairs_unknown_ids_and_unbounded_passages(self):
        from benchmarks.retrieval.report import validate_rows
        from benchmarks.retrieval.run import case_digest
        rows = [sample("x", "second", 0, "a", "b"), sample("x", "basic", 0, "a", "b")]
        for row in rows:
            row.update(ranks=["wiki/0000000000000001.md", "wiki/0000000000000002.md"],
                       expected=["wiki/0000000000000001.md", "wiki/0000000000000002.md"])
        meta = {"engines": ["second", "basic"], "repetitions": 1, "questions": 1, "suite": "smoke",
                "settings": {"k": 5, "characters_per_rank": 400, "query_style": "natural"},
                "case_digest": case_digest(rows[:1])}
        validate_rows(meta, rows)
        for bad in (rows[:1], rows+rows[:1], [rows[0], dict(rows[1], characters=2001)],
                    [rows[0], dict(rows[1], ranks=["private/path"])],
                    [rows[0], dict(rows[1], evidence_ranks=[3])], [rows[0], dict(rows[1], id="different")]):
            with self.assertRaises(ValueError):
                validate_rows(meta, bad)


class KeywordTests(unittest.TestCase):
    def test_short_keywords_use_only_unjudged_corpus_statistics_and_query_order(self):
        from benchmarks.retrieval.run import keyword_query, frequencies
        counts = frequencies([b"Hat vendor city city", b"Hat new city", "帽子 Магазин hat".encode()])
        self.assertEqual(counts["city"], 2)
        self.assertEqual(keyword_query("Hat: CITY vendor hat unknown?", counts), "city vendor")
        self.assertEqual(keyword_query("Магазин and vendor city", counts), "магазин vendor")
        self.assertEqual(keyword_query("Where is it?", counts), "Where is it?")

    def test_protocol_cannot_pair_raw_and_keyword_inputs(self):
        from benchmarks.retrieval.run import run
        with tempfile.TemporaryDirectory() as work:
            with self.assertRaises(ValueError):
                run("longmemeval", ("second",), Path(work)/"bad", repeats=1,
                    source=Path("absent"), style="keywords")
