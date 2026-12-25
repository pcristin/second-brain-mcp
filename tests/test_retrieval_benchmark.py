"""Independent checks on the authored Markdown benchmark, with no search calls."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import build_retrieval_corpus as builder


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "benchmarks/retrieval/v2"


def rows(raw):
    return list(map(json.loads, raw.splitlines()))


class BenchmarkTests(unittest.TestCase):
    def test_long_topics_balance_passage_placement_without_mixing_note_sizes(self):
        files = builder.frozen_files(1000, version=2)
        pages = {k.removeprefix("snapshot/"): v for k, v in files.items() if k.startswith("snapshot/")}
        self.assertEqual(sum(len(data.decode()) > 400 for data in pages.values()), 192)
        by_topic = defaultdict(set)
        for path in (DATA / "notes").glob("*.jsonl"):
            for row in rows(path.read_bytes()):
                text = f"# {row['title']}\n\n{row['body']}\n"
                by_topic[row["note_id"].partition("-")[0]].add("long" if len(text) > 400 else "short")
        self.assertTrue(all(len(options) == 1 for options in by_topic.values()))
        long_topics = {key for key, options in by_topic.items() if "long" in options}
        self.assertEqual(len(long_topics), 24)
        labels = rows(files["judgments.jsonl"])
        for row in labels:
            self.assertEqual(row["note_length"], "long" if row["topic"] in long_topics else "short")
        for split, n in (("development", 4), ("held_out", 20)):
            group = [row for row in labels if row["topic"] in long_topics and row["split"] == split]
            self.assertEqual(len(group), 6 * n)
            self.assertEqual(Counter(r["period"] for r in group if "period" in r),
                             {"earlier": n // 2, "later": n // 2})
            self.assertEqual(Counter(r["language"] for r in group if r["category"] == "multilingual"),
                             {key: n // 4 for key in ("de", "es", "fr", "ru")})
            if split == "held_out":
                self.assertEqual(Counter(r["domain"] for r in group), {d: 12 for d in builder.DOMAINS})
                self.assertEqual(Counter(r["evidence_position"] for r in group if r["evidence"]),
                                 {"early": 45, "late": 55})
            late = Counter()
            by_project = Counter()
            for row in group:
                section = "early"
                for span, path in zip(row["evidence"], row["expected_paths"], strict=True):
                    raw = pages[path]
                    start = len(raw[:span["start_byte"]].decode())
                    end = len(raw[:span["end_byte"]].decode())
                    self.assertTrue(start >= 400 or end <= 400)
                    if start >= 400:
                        section = "late"
                        late[row["category"]] += 1
                        by_project[row["topic"]] += 1
                self.assertEqual(row.get("evidence_position"), section if row["evidence"] else None)
            self.assertEqual(late, {"exact": n // 2, "paraphrase": n // 2, "multilingual": n // 2,
                                    "multi_page": n, "superseded": n // 2})
            self.assertEqual(list(by_project.values()), [3] * n)

    def test_domain_rejects_moved_development_topics_and_missing_project_notes(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(builder, "DOMAINS", ("office",)):
            data = Path(tmp)
            for kind, key, value in (("notes", "note_id", "office02-extra"),
                                     ("questions", "split", "held_out")):
                source = rows((DATA / kind / "office.jsonl").read_bytes())
                (data / kind).mkdir()
                source[0][key] = value
                (data / kind / "office.jsonl").write_bytes(b"".join(builder.encode(r) for r in source))
                with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "topic"):
                    list(builder.source_rows(data, kind, 2))

    def test_title_alone_is_insufficient_evidence_and_exact_requires_title(self):
        row = rows((DATA / "questions/office.jsonl").read_bytes())[0]
        self.assertEqual(row["category"], "exact")
        name = next(iter(row["evidence"]))
        page = {name: ("doc", b"# Title\n\nEvidence.\n")}
        for query, quote in (("Find Title", "Title"), ("Find something", "Evidence.")):
            q = dict(row, domain="office", query=query, evidence={name: quote})
            with self.subTest(query=query), patch.object(builder, "source_rows", return_value=[q]):
                with self.assertRaisesRegex(ValueError, "title|body"):
                    builder.scoring_files(DATA, page, version=2)

    def test_v2_notes_require_a_source_id_and_nonblank_title_and_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "v2"
            shutil.copytree(DATA, data)
            path = data / "notes/office.jsonl"
            first, rest = path.read_bytes().split(b"\n", 1)
            note = json.loads(first)
            for bad in ([], {}, note | {"note_id": " "}, note | {"title": 7},
                        note | {"body": "\t"}, note | {"unexpected": "extra"}):
                path.write_bytes(builder.encode(bad) + rest)
                with self.subTest(members=list(bad)), self.assertRaises(ValueError):
                    builder.build_files(1000, data, version=2)

    def test_malformed_authored_questions_are_rejected_before_freezing(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "v2"
            shutil.copytree(DATA, data)
            path = data / "questions/office.jsonl"
            source = rows(path.read_bytes())
            by_category = {r["category"]: r for r in source if r["topic"] == "office01"}
            exact = by_category["exact"]
            name = next(iter(exact["evidence"]))
            for category, change in (
                ("exact", {"id": "  "}),
                ("paraphrase", {"id": 42}),
                ("exact", {"query": None}),
                ("exact", {"evidence": {name: 12}}),
                ("exact", {"evidence": {" ": "an excerpt"}}),
                ("paraphrase", {"evidence": exact["evidence"]}),
                ("unanswerable", {"evidence": []}),
                ("unanswerable", {"reason": " \t "}),
                ("superseded", {"reason": 123}),
                ("exact", {"period": "later"}),
                ("multilingual", {"language": []}),
                ("superseded", {"topic": {}}),
            ):
                target = by_category[category]
                path.write_bytes(b"".join(builder.encode(r | change if r is target else r) for r in source))
                with self.subTest(category=category, change=change), self.assertRaises(ValueError):
                    builder.build_files(1000, data, version=2)

    def test_duplicate_members_cannot_silently_replace_a_note_or_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "v2"
            shutil.copytree(DATA, data)
            for kind, member in (("questions", "id"), ("questions", "evidence"), ("notes", "title")):
                path = data / kind / "office.jsonl"
                source = (DATA / kind / "office.jsonl").read_bytes()
                first = rows(source)[0]
                if member == "evidence":
                    member = next(iter(first["evidence"]))
                token = json.dumps(member).encode() + b":"
                self.assertIn(token, source)
                path.write_bytes(source.replace(token, token + b'"ignored",' + token, 1))
                with self.subTest(member=member), self.assertRaises(ValueError):
                    builder.build_files(1000, data, version=2)
                path.write_bytes(source)

    def test_v2_has_an_explicit_size_and_cannot_change_v1(self):
        with self.assertRaisesRegex(ValueError, "mixed"):
            builder.note_lengths({"arts01-a": ("first", b"x" * 399),
                                  "arts01-b": ("second", b"x" * 401)})
        self.assertEqual(builder.note_lengths({"arts01-a": ("first", "я".encode()*400),
                                               "arts02-b": ("second", "я".encode()*401)}),
                         {"arts01": "short", "arts02": "long"})
        with self.assertRaises(ValueError):
            builder.build_files(100, version=2)
        with self.assertRaises(ValueError):
            builder.build_files(1000, version=3)
        for size in (100, 1000):
            self.assertEqual(builder.frozen_files(size), builder.frozen_files(size, version=1))

    def test_two_opaque_disjoint_splits_with_balanced_topics_and_dates(self):
        files = builder.frozen_files(1000, version=2)
        self.assertEqual(len(files), 1004)
        manifest = json.loads(files["manifest.json"])
        self.assertEqual((manifest["version"], manifest["seed"], manifest["size"]), (2, 2837, 1000))
        self.assertEqual(sha256(files["manifest.json"]).hexdigest(), json.loads((DATA / "checksums.json").read_text())["1000"])
        docs = {p.removeprefix("snapshot/"): data for p, data in files.items() if p.startswith("snapshot/")}
        self.assertEqual(len(set(docs.values())), 1000)
        self.assertEqual({d["path"]: d["sha256"] for d in manifest["documents"]},
                         {p: sha256(raw).hexdigest() for p, raw in docs.items()})
        judgments = rows(files["judgments.jsonl"])
        self.assertEqual(len(judgments), 720)
        labels = {item["id"]: item for item in judgments}
        topics = defaultdict(set)
        languages, periods, counts = Counter(), Counter(), Counter()
        seen = set()
        for split, n in (("development", 20), ("held_out", 100)):
            queries = rows(files[f"{split}.jsonl"])
            self.assertEqual(len(queries), n * 6)
            self.assertEqual([q["id"] for q in queries], sorted(q["id"] for q in queries))
            for query in queries:
                self.assertEqual(set(query), {"id", "query"})
                self.assertRegex(query["id"], r"^q-[0-9a-f]{16}$")
                self.assertNotIn(query["id"], seen)
                seen.add(query["id"])
                item = labels[query["id"]]
                self.assertEqual(item["split"], split)
                category = item["category"]
                topic = item["topic"]
                topics[split].add(topic)
                counts[topic, category] += 1
                if category == "multilingual":
                    languages[split, item["language"]] += 1
                else:
                    self.assertEqual(item["language"], "en")
                if category == "superseded":
                    periods[split, item["period"]] += 1
                    self.assertIn("2025", item["evidence"][0]["quote"])
                if category in {"superseded", "unanswerable"}:
                    self.assertTrue(item["reason"].strip())
                expected = {"multi_page": 2, "unanswerable": 0}.get(category, 1)
                self.assertEqual(len(set(item["expected_paths"])), expected)
                self.assertEqual(len(item["evidence"]), expected)
                for span, path in zip(item["evidence"], item["expected_paths"], strict=True):
                    self.assertEqual(path, f"wiki/{span['document_id']}.md")
                    raw = docs[path]
                    self.assertEqual(raw[span["start_byte"]:span["end_byte"]].decode(), span["quote"])
                    self.assertIn(span["quote"], raw.decode().split("\n\n", 1)[1])
                    if category == "exact":
                        self.assertIn(raw.decode().splitlines()[0][2:], query["query"])
            self.assertEqual(len(topics[split]), n)
            for language in ("de", "es", "fr", "ru"):
                self.assertEqual(languages[split, language], n // 4)
            for period in ("earlier", "later"):
                self.assertEqual(periods[split, period], n // 2)
        self.assertEqual(seen, labels.keys())
        self.assertTrue(topics["development"].isdisjoint(topics["held_out"]))
        self.assertEqual(counts, {(t, c): 1 for t in set.union(*topics.values()) for c in
                                  ("exact", "paraphrase", "multilingual", "multi_page", "superseded", "unanswerable")})

    def test_cli_rebuild_and_verify_and_reject_cross_version_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "bundle"
            script = ROOT / "scripts/build_retrieval_corpus.py"
            cmd = [sys.executable, script, target, "--version", "2"]
            receipt = json.loads(subprocess.check_output(cmd))
            self.assertEqual((receipt["version"], receipt["size"]), (2, 1000))
            self.assertEqual(json.loads(subprocess.check_output([*cmd, "--verify"])), receipt)
            wrong = subprocess.run([sys.executable, script, target, "--size", "1000", "--verify"], capture_output=True)
            self.assertNotEqual(wrong.returncode, 0)

    def test_benchmark_pages_carry_neither_judgments_nor_whole_questions(self):
        files = builder.frozen_files(1000, version=2)
        pages = [data.decode() for path, data in files.items() if path.startswith("snapshot/")]
        indexed = "\n".join(pages)
        for field in ("expected_paths", "reference_date", "document_id", "held_out", "start_byte"):
            self.assertFalse(field in indexed, field)
        self.assertEqual(len({page.splitlines()[0].casefold() for page in pages}), 1000)
        self.assertEqual(len({page.split("\n\n", 1)[1].casefold() for page in pages}), 1000)
        for split in ("development", "held_out"):
            for item in rows(files[f"{split}.jsonl"]):
                self.assertFalse(item["id"] in indexed or item["query"] in indexed, item["id"])

        # The indexer has no use for a topic ID or split marker. Every
        # reference quote must come from a different original page.
        judgments = rows(files["judgments.jsonl"])
        self.assertFalse(any(j["topic"] in indexed for j in judgments))
        self.assertEqual(len({path for j in judgments for path in j["expected_paths"]}), 720)
        self.assertEqual(sum(len(j["expected_paths"]) for j in judgments), 720)

    def test_questions_cannot_change_the_index_and_the_manifest_rejects_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "v2"
            shutil.copytree(DATA, data)
            before = builder.frozen_files(1000, data, version=2)
            path = data / "questions/software.jsonl"
            source = rows(path.read_bytes())
            item = next(q for q in source if q["category"] == "paraphrase")
            item["query"] += " QUERY-CANARY"
            path.write_bytes(b"".join(builder.encode(r) for r in source))
            after = builder.build_files(1000, data, version=2)
            self.assertEqual({k for k in after if after[k] != before[k]}, {"manifest.json", f"{item['split']}.jsonl"})
            with self.assertRaisesRegex(ValueError, "frozen"):
                builder.frozen_files(1000, data, version=2)

    def test_record_order_and_evidence_key_order_do_not_change_frozen_v2(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "v2"
            shutil.copytree(DATA, data)
            expected = builder.frozen_files(1000, data, version=2)
            path = data / "questions/software.jsonl"
            source = rows(path.read_bytes())
            for entry in source:
                entry["evidence"] = dict(reversed(list(entry["evidence"].items())))
            path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in reversed(source)),
                            encoding="utf-8")
            actual = builder.build_files(1000, data, version=2)
            self.assertEqual([key for key in expected if expected[key] != actual[key]], [])

    def test_relabeling_a_date_or_language_invalidates_the_design_before_freezing(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "v2"
            shutil.copytree(DATA, data)
            path = data / "questions/software.jsonl"
            for category, key, choices in (("superseded", "period", ("earlier", "later")),
                                            ("multilingual", "language", ("fr", "es"))):
                source = rows((DATA / "questions/software.jsonl").read_bytes())
                item = next(q for q in source if q["category"] == category)
                item[key] = next(choice for choice in choices if choice != item[key])
                path.write_bytes(b"".join(builder.encode(r) for r in source))
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, "unbalanced"):
                    builder.build_files(1000, data, version=2)
