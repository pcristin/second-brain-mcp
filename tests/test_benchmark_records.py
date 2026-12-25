"""Test audit trails and comparisons using generated local search responses."""
from __future__ import annotations

from copy import deepcopy
import gzip
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmarks.retrieval import report, run
from benchmarks.retrieval.client import Client, AdapterError
from scripts.build_retrieval_corpus import frozen_files


class RecordsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.out = Path(cls.temp.name) / "smoke"
        info = dict(run.local_info(), dirty=False, revision="f"*40, cpu="Test CPU", cores=2, ram_mib=1024)
        with patch.object(run, "local_info", return_value=info):
            if not run.run("smoke", ["second"], cls.out, repeats=1):
                raise AssertionError("smoke fixture contains failed or degraded searches")
        cls.meta, cls.rows = report.load_run(cls.out)

    def test_provenance_records_distinguish_input_and_judgments(self):
        manifest = frozen_files(100)["manifest.json"]
        self.assertEqual(self.meta["snapshot_sha256"], json.loads(manifest)["snapshot_sha256"])
        self.assertEqual(self.meta["corpus_manifest_sha256"], sha256(manifest).hexdigest())
        self.assertRegex(self.meta["query_sha256"], "^[0-9a-f]{64}$")
        self.assertRegex(self.meta["environment"]["harness_sha256"], "^[0-9a-f]{64}$")
        self.assertEqual(self.meta["costs"]["second"]["documents"], 100)
        self.assertEqual(self.meta["settings"]["model_calls"], 0)
        self.assertEqual(self.meta["settings"]["characters_per_rank"], 400)
        self.assertEqual(self.meta["settings"]["k"], 5)
        self.assertNotIn(self.temp.name, json.dumps(self.meta))

    def test_index_digest_is_a_fingerprint_of_inspected_path_and_hash_pairs(self):
        docs = run.dataset("smoke")[0]
        pairs = sorted([name, sha256(content).hexdigest()] for name, content in docs.items())
        expected = sha256(json.dumps(pairs, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(self.meta["costs"]["second"]["index_sha256"], expected)
        self.assertNotEqual(self.meta["snapshot_sha256"], expected)

    def test_cpu_descriptions_are_safe_to_export_or_treated_as_unknown(self):
        for label, expected in [("Example CPU w/ Graphics", "Example CPU with Graphics"),
                                ("Example CPU /private", None), ("", None), ("Test Chip @ 2.4 GHz", "Test Chip @ 2.4 GHz")]:
            with self.subTest(label=label), patch.object(Path, "read_text", return_value="model name: " + label):
                cpu = run.host_info()["cpu"]
            self.assertEqual(cpu, expected)

    def test_missing_platform_counters_allow_scoring_but_disable_latency_comparison(self):
        with patch.object(Path, "read_text", side_effect=FileNotFoundError), \
                patch.object(run.os, "sched_getaffinity", create=True, side_effect=AttributeError), \
                patch.object(run.os, "cpu_count", return_value=4), \
                patch.object(run.os, "sysconf", side_effect=ValueError):
            info = run.local_info()
        self.assertEqual((info["cpu"], info["cores"], info["ram_mib"]), (None, 4, None))
        data = (dict(self.meta, environment=info), self.rows)
        with patch.object(report, "load_run", return_value=data):
            result = report.baseline("old", "new")
        self.assertIsNone(result["latency_delta_ms"])
        self.assertEqual(result["coverage_at_5"]["delta"], 0)

    def test_repeat_checks_engine_runtime_index_and_fixture_but_allows_measured_cost_drift(self):
        changed = deepcopy(self.meta)
        changed["costs"]["second"]["index_ms"] += 10
        with patch.object(report, "load_run", side_effect=[(self.meta, self.rows), (changed, self.rows)]):
            self.assertEqual(report.repeat_count("old", "new"), 30)
        for field in ("corpus_manifest_sha256", "external_sha256", "shared_sessions", "engines",
                      "repetitions", "environment", "runtime", "version", "documents", "index_sha256"):
            other = deepcopy(changed)
            if field in ("runtime", "version", "documents", "index_sha256"):
                other["costs"]["second"][field] = "changed"
            else:
                other[field] = "changed"
            with self.subTest(field=field), patch.object(report, "load_run",
                    side_effect=[(self.meta, self.rows), (other, self.rows)]), self.assertRaises(ValueError):
                report.repeat_count("old", "new")

    def test_manifests_bind_peer_versions_and_worker_runtimes(self):
        from benchmarks.retrieval import client, protocol
        from benchmarks.retrieval.tools.provenance import lock_hashes

        for name, runtime in (("basic", "python 3.12.3"), ("qmd", "node 24.24.0")):
            meta = deepcopy(self.meta)
            meta["engines"] = [name]
            meta["environment"]["peer_install"] = {
                "locks": lock_hashes(), "node_metadata_sha256": "0"*64, "python_metadata_sha256": "1"*64}
            costs = meta["costs"][name] = meta["costs"].pop("second")
            costs.update(version=client.PEERS[name], runtime=runtime)
            protocol.validate_manifest(meta)
            for change in ({"version": "0.0.1"}, {"runtime": "node 22.15.0" if name == "qmd" else "python 3.8.2"}):
                other = deepcopy(meta)
                other["costs"][name].update(change)
                with self.subTest(engine=name, change=change), self.assertRaises(ValueError):
                    protocol.validate_manifest(other)

    def test_publication_checks_nested_metadata_and_protocol_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / "run", Path(tmp) / "archive"
            source.mkdir()
            for path in self.out.iterdir():
                (source / path.name).write_bytes(path.read_bytes())
            for field, value in [
                ("private_note", "PRIVATE"), ("environment.trace", "PRIVATE"),
                ("environment.cpu", "/private/config"), ("environment.peer_install", {"trace": "PRIVATE"}),
                ("costs.second.startup_ms", -1), ("costs.second.trace", "PRIVATE"),
                ("costs.second.runtime", "PRIVATE"), ("costs.second.index_sha256", "PRIVATE"),
                ("settings.seed", 0), ("settings.model_calls", 1), ("settings.deadline_seconds", 0),
                ("settings.transport", "http"), ("settings.basic_index_concurrency", False),
                ("settings.reformulation", "unknown"), ("settings.trace", "PRIVATE"),
            ]:
                meta = deepcopy(self.meta)
                *path, attr = field.split(".")
                current = meta
                for part in path:
                    current = current[part]
                current[attr] = value
                (source / "manifest.json").write_bytes(json.dumps(meta).encode())
                with self.subTest(field=field), self.assertRaises(ValueError):
                    report.archive(source, target)
                if target.exists():
                    self.fail("archive created before validation")

    def test_external_summary_checks_other_positives_apart_from_temporal_questions(self):
        positives = [row for row in self.rows if row["expected"]]
        negative = next(row for row in self.rows if not row["expected"])
        rows = [
            dict(positives[0], category="temporal-reasoning", ranks=[], characters=0, evidence_ranks=None),
            dict(positives[1], category="multi-session", ranks=positives[1]["expected"],
                 characters=0, evidence_ranks=None),
            dict(negative, category="abstention"),
        ]
        meta = dict(self.meta, suite="longmemeval", shared_sessions=[], questions=len(rows),
                    case_digest=report.case_digest(rows))
        stats = report.summary(meta, rows)["engines"]["second"]
        self.assertEqual(stats["overall"]["coverage_at_5"], .5)
        self.assertEqual(stats["category"]["temporal-reasoning"]["coverage_at_5"], 0)
        other = stats["other_positives"]
        self.assertEqual((other["questions"], other["negatives"], other["coverage_at_5"]), (1, 0, 1))
        table = report.render(meta, rows)
        self.assertIn("Other positives | 1 |", table)
        self.assertIn("Startup, indexing and auxiliary storage are medians across histories.", table)
        self.assertIn("Peak memory is the maximum across histories.", table)
        self.assertNotIn("Other positives", report.render(self.meta, self.rows))

    def test_baseline_refuses_different_protocol_workload_or_reformulation(self):
        same = report.baseline(self.out, self.out)
        self.assertEqual(same["coverage_at_5"], {"delta": 0, "ci95": [0, 0]})
        self.assertEqual(same["new_misses"], [])
        self.assertEqual(same["recoveries"], [])
        self.assertEqual(same["latency_delta_ms"]["p95"], 0)
        data = deepcopy(self.rows)
        winner = next(r for r in data if r["expected"] and set(r["expected"]).issubset(r["ranks"]))
        winner.update(ranks=[], evidence_ranks=[], characters=0)
        with patch.object(report, "load_run",
                          side_effect=[(self.meta, self.rows), (self.meta, data)]):
            change = report.baseline("old", "new")
            self.assertEqual(change["new_misses"], [winner["id"]])
            self.assertLess(change["coverage_at_5"]["delta"], 0)
        other_host = deepcopy(self.meta)
        other_host["environment"]["cpu"] = "another machine"
        with patch.object(report, "load_run",
                          side_effect=[(self.meta, self.rows), (other_host, data)]):
            self.assertIsNone(report.baseline("old", "new")["latency_delta_ms"])
        for key in ("query_sha256", "snapshot_sha256", "corpus_manifest_sha256", "case_digest"):
            other = {**self.meta, key: "e"*64}
            with patch.object(report, "load_run", side_effect=[(self.meta, self.rows), (other, self.rows)]):
                with self.assertRaises(ValueError, msg=key):
                    report.baseline("old", "new")
        other = deepcopy(self.meta)
        other["settings"]["query_style"] = "keywords"
        with patch.object(report, "load_run", side_effect=[(self.meta, self.rows), (other, self.rows)]):
            with self.assertRaises(ValueError):
                report.baseline("old", "new")

    def test_impossible_or_leaking_rows_fail_before_summary(self):
        positive = next(row for row in self.rows if row["expected"])
        for edits in ({"characters": 1, "ranks": [], "evidence_ranks":[]},
                      {"characters": 0, "ranks": positive["expected"], "evidence_ranks": [1]},
                      {"latency_ms": True}, {"latency_ms": float("nan")},
                      {"evidence_ranks": None}, {"rep": False}, {"answer": "PRIVATE"},
                      {"id": "PRIVATE"}, {"engine": "external"}, {"error":"leaked response"},
                      {"error": "timeout", "ranks": positive["expected"], "evidence_ranks": [1]}):
            rows = [dict(row, **edits) if row is positive else row for row in self.rows]
            with self.subTest(fields=sorted(edits)), self.assertRaises(ValueError):
                report.validate_rows(self.meta, rows)
        for change in ({"engines":["second", "second"]}, {"repetitions": True},
                       {"questions": 0}, {"settings": {**self.meta["settings"], "k": 9}}):
            with self.assertRaises(ValueError, msg=str(change)):
                report.validate_rows({**self.meta, **change}, self.rows)

    def test_tables_separate_requests_from_questions_and_expose_per_slice_latency(self):
        content = (self.out / "report.md").read_text(encoding="utf-8")
        self.assertIn("--suite smoke --style natural --repeats 1 --engines second", content)
        self.assertNotIn("--tools", content)
        self.assertNotIn(self.temp.name, content)
        self.assertIn("Questions | Requests | False positives", content)
        self.assertIn("Quotes@5 | p50 ms | p95 ms | Errors |", content)
        metrics = json.loads((self.out / "summary.json").read_bytes())["engines"]["second"]["overall"]
        self.assertEqual(metrics["positive_requests"], 25)
        self.assertEqual(metrics["positives"], 25)
        self.assertEqual(metrics["observations"], 30)

    def test_archive_has_only_reproducible_reports_and_rows(self):
        public = Path(self.temp.name) / "public"
        report.archive(self.out, public)
        self.assertEqual({f.name for f in public.iterdir()},
                         {"manifest.json","rows.jsonl.gz","report.md","summary.json"})
        self.assertEqual(report.load_run(public), (self.meta, self.rows))
        self.assertEqual((public/"report.md").read_bytes(), (self.out/"report.md").read_bytes())
        report.verify(public)
        with self.assertRaises(FileExistsError):
            report.archive(self.out, public)
        (public/"report.md").write_text("edited by hand\n")
        with self.assertRaises(ValueError):
            report.verify(public)
        (public/"report.md").write_bytes((self.out/"report.md").read_bytes())
        (public/"summary.json").write_text("{}")
        with self.assertRaises(ValueError):
            report.verify(public)
        (public/"rows.jsonl.gz").write_bytes(gzip.compress(b"{}\n"))
        with self.assertRaises(ValueError):
            report.load_run(public)

    def test_single_pass_reports_and_original_v1_wording(self):
        # The initial v1 renderer always used the plural. An older measurement
        # should remain verifiable, but a new archive uses current wording.
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "run"
            report.archive(self.out, source)
            path = source / "report.md"
            canonical = path.read_bytes()
            self.assertIn(b"1 measured pass per engine.", canonical)
            previous = canonical.replace(b"1 measured pass per engine.", b"1 measured passes per engine.")
            path.write_bytes(previous)
            with self.assertRaises(ValueError):
                report.verify(source)
            metadata = deepcopy(self.meta)
            metadata["environment"]["harness_sha256"] = "fd48eb87dc64e3e8d17206e78f3c6c54d71681cf505758e4266cb198ac873364"
            (source / "manifest.json").write_text(json.dumps(metadata), encoding="utf-8")
            report.verify(source)
            public = Path(tmp) / "public"
            report.archive(source, public)
            self.assertEqual((public / "report.md").read_bytes(), canonical)
            path.write_bytes(previous + b"changed\n")
            with self.assertRaises(ValueError):
                report.verify(source)

    def test_publication_requires_an_identifiable_clean_revision(self):
        for dirty, revision in ((True, "0" * 40), (None, None), (False, "missing")):
            meta = deepcopy(self.meta)
            meta["environment"].update(dirty=dirty, revision=revision)
            destination = Path(self.temp.name) / "unverified"
            with self.subTest(revision=revision), patch.object(report, "load_run", return_value=(meta, self.rows)):
                with self.assertRaises(ValueError):
                    report.archive(self.out, destination)
            self.assertFalse(destination.exists())

    def test_smoke_rerun_matches_order_judgments_errors_and_budget(self):
        newer = deepcopy(self.rows)
        for row in newer:
            row["latency_ms"] += 5
        self.assertTrue(report.same_results(self.rows, newer))
        newer[0]["characters"] += 1
        self.assertFalse(report.same_results(self.rows, newer))
        self.assertFalse(report.same_results(self.rows, self.rows[::-1]))
        self.assertFalse(report.same_results(self.rows, self.rows[:-1]))


class ControlTests(unittest.TestCase):
    def test_checkout_output_is_rejected_before_creating_a_directory(self):
        with patch.object(Path, "mkdir", side_effect=AssertionError("checkout was touched")):
            with self.assertRaisesRegex(ValueError, "outside"):
                run.run("smoke", ["second"], run.ROOT / "untracked-benchmark-output")

    def test_tool_installation_binds_locks_and_installed_distributions(self):
        from benchmarks.retrieval.tools import provenance

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in provenance.LOCKS:
                (root / name).write_bytes((run.HERE / "tools" / name).read_bytes())
            node = root / "node_modules/peer/package.json"
            dist = root / ".venv/lib/python3.12/site-packages/peer.dist-info/METADATA"
            for item in (node, dist):
                item.parent.mkdir(parents=True)
                item.write_text("version 1")
            with self.assertRaises(ValueError):
                provenance.verify(root)
            provenance.stamp(root)
            original = provenance.verify(root)
            for item in (node, dist, root / "requirements.txt", root / "package-lock.json"):
                data = item.read_bytes()
                item.write_text("changed dependency")
                with self.subTest(file=item.name), self.assertRaises(ValueError):
                    provenance.verify(root)
                item.write_bytes(data)
            self.assertEqual(provenance.verify(root), original)

    def test_index_must_match_every_input_path_and_original_bytes(self):
        key = "wiki/0000000000000001.md"
        raw = b"# Test\n\nPaper."
        record = {key: raw}
        valid = [[key, sha256(raw).hexdigest()]]
        for indexed in ([], valid * 2, [[key, "stale"]], ["other"], None):
            with self.subTest(indexed=indexed), patch.object(Client, "request", return_value={"indexed": indexed}):
                with self.assertRaises(AdapterError):
                    Client("second", None, record).inspect()
        with patch.object(Client, "request", return_value={"indexed": valid}):
            Client("second", None, record).inspect()

    def test_short_read_or_adapter_fault_cannot_turn_into_success(self):
        key = "wiki/0000000000000001.md"
        client = Client("second", None, {key: b"Markdown"})
        with patch.object(client, "request", side_effect=AdapterError("timeout")):
            result, state, _ = client.search("ignored")
            self.assertEqual((result, state), ([], "timeout"))
        self.assertEqual(client.search("unused")[:2], ([], "unavailable"))

    def test_isolated_histories_never_share_a_project_or_a_query(self):
        doc = "wiki/0000000000000001.md"
        histories = [
            ({doc: f"# Tiny\n\n{key}.\n".encode()},
             {"id":f"q-{n:016x}", "category":"test", "topic":f"{n:016x}",
              "expected_paths":[doc], "query":key})
            for n, key in enumerate(["Zandora", "Fluorovel"])
        ]
        inputs = []
        method = Client.search

        def probe(client, query):
            inputs.append((client.base, query, client.corpus))
            return method(client, query)

        with tempfile.TemporaryDirectory() as tmp, patch.object(run, "histories", return_value=histories), \
                patch.object(Client, "search", new=probe):
            rows = []
            ret = run.record_histories(None, ["second"], None, tmp, rows.append)
            self.assertEqual(ret[0], 2)
            digest = sha256()
            for docs, case in histories:
                pairs = sorted([name, sha256(content).hexdigest()] for name, content in docs.items())
                index = sha256(json.dumps(pairs, separators=(",", ":")).encode()).hexdigest()
                digest.update(f"{case['id']} {index}\n".encode())
            self.assertEqual(ret[2]["second"]["index_sha256"], digest.hexdigest())
            self.assertEqual(len(rows), 2)
            self.assertEqual([item["ranks"] for item in rows], [[doc], [doc]])
            self.assertEqual(len({root for root, _, _ in inputs}), 2)
            for i, (root, query, docs) in enumerate(inputs):
                self.assertFalse(root.exists())
                self.assertEqual(query, histories[i][1]["query"])
                self.assertNotIn(query.encode(), histories[1-i][0][doc])
                self.assertNotIn(query, str(rows))
                self.assertEqual(docs, histories[i][0])

    def test_repeated_support_groups_transitively_without_changing_the_primary_measure(self):
        # A session shared only as a distractor never links the questions.
        words = [("amber",), ("amber", "brass"), ("brass",), ("dune",), ()]
        cases = []
        ids = [f"q-{i:016x}" for i in range(len(words))]
        for i, answers in enumerate(words):
            docs = {f"wiki/{i * 10 + j:016x}.md": f"# Day {i}\n\nUser: {word}.\n".encode()
                    for j, word in enumerate([*answers, "unrelated"])}
            cases.append((docs, {"id": ids[i], "topic": f"{i:016x}", "query": "example",
                                 "category": "test", "expected_paths": list(docs)[:-1]}))

        cost = dict(startup_ms=2, index_ms=1, auxiliary_bytes=5, version="1", runtime="test", documents=1,
                    index_sha256="a"*64)
        with tempfile.TemporaryDirectory() as tmp, patch.object(run, "histories", return_value=cases), \
                patch.object(Client, "prepare", return_value=cost), \
                patch.object(Client, "search", return_value=([], "", 1)):
            left = []
            n, hashes, costs = run.record_histories(None, ["second"], None, tmp, left.append)
        self.assertEqual(hashes["shared_sessions"], [ids[:2], ids[1:3]])
        self.assertNotIn("amber", json.dumps(hashes))
        self.assertNotIn(sha256(b"User: amber.\n").hexdigest(), json.dumps(hashes))
        meta = dict(hashes, suite="longmemeval", questions=n, repetitions=1, engines=["second", "basic"],
                    settings={"k": 5, "characters_per_rank": 400, "query_style": "natural"},
                    costs={**costs, "basic": costs["second"]}, case_digest=report.case_digest(left))
        for row in left[:3]:
            row["ranks"] = row["expected"]
        right = [dict(r, engine="basic", ranks=[]) for r in left]
        result = report.summary(meta, left + right)
        primary = result["paired"]["second minus basic"]
        linked = result["paired_by_support"]["second minus basic"]
        self.assertEqual((primary["clusters"], linked["clusters"]), (4, 2))
        self.assertEqual(primary["coverage_at_5"]["delta"], .75)
        self.assertEqual(linked["coverage_at_5"]["delta"], .75)
        self.assertEqual(linked["coverage_at_5"]["ci95"], [0, 1])
        self.assertIn("shared session text", report.render(meta, left + right, result))
        self.assertEqual(len({r["topic"] for r in left}), n)
        previous = (dict(meta, engines=["second"]), [dict(r, engine="second") for r in right])
        with patch.object(report, "load_run", side_effect=[previous, (meta, left + right)]):
            self.assertEqual(report.baseline("old", "new")["by_support"], linked)
        for invalid in (None, "bad", [ids[:1]], [[ids[0], ids[0]]], [[ids[0], ids[-1]]],
                        [ids[:2], ids[:2]], [[ids[0], "unknown"]]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                report.validate_rows(dict(meta, shared_sessions=invalid), left + right)

    def test_same_query_cannot_carry_results_into_a_new_history(self):
        doc = "wiki/0000000000000001.md"
        query = "coriandermill"
        examples = [
            ({doc: b"# A\n\nI left my vase at Coriandermill.\n"},
             {"id": "q-0000000000000001", "topic": "0000000000000001", "category": "single-session-user",
              "query": query, "expected_paths": [doc]}),
            ({doc: b"# B\n\nThe curtains arrived this morning.\n"},
             {"id":"q-0000000000000002", "topic":"0000000000000001", "category":"abstention",
              "query":query, "expected_paths":[]}),
        ]
        with tempfile.TemporaryDirectory() as tmp, patch.object(run, "histories", return_value=examples):
            directory = Path(tmp) / "trial"
            self.assertTrue(run.run("longmemeval", ["second"], directory, repeats=1, source=Path("toy")))
            report.verify(directory)
            meta, rows = report.load_run(directory)
            self.assertEqual(meta["questions"], 2)
            self.assertEqual([r["ranks"] for r in rows], [[doc], []])
            self.assertTrue(all(r["evidence_ranks"] is None for r in rows))
            for file in directory.iterdir():
                text = file.read_text(encoding="utf-8").casefold()
                self.assertFalse(any(word in text for word in (query, "curtains", "vase")))
            overall = json.loads((directory / "summary.json").read_bytes())["engines"]["second"]["overall"]
            self.assertEqual(overall["no_answer"]["abstentions"], 1)
            self.assertEqual(overall["coverage_at_5"], 1)
            self.assertIsNone(overall["excerpt_coverage_at_5"])
            self.assertIn('--source "$SOURCE"', (directory / "report.md").read_text(encoding="utf-8"))
