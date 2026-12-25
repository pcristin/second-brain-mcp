"""Check the portable retrieval fixture independently of any retrieval engine."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/build_retrieval_corpus.py"
DATA = ROOT / "benchmarks/retrieval/v1"


def read_rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def digest(data):
    return hashlib.sha256(data).hexdigest()


class RetrievalCorpusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def run_cli(self, output, size=100, *, verify=False, success=True):
        args = [sys.executable, str(SCRIPT), "--size", str(size), str(output)]
        if verify:
            args.append("--verify")
        result = subprocess.run(args, cwd=self.root, capture_output=True, text=True)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn(str(self.root), result.stdout)
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("PRIVATE-CANARY", result.stderr + result.stdout)

    def test_frozen_snapshots_rebuild_byte_for_byte_and_have_stable_ids(self):
        previous = {}
        for size in (100, 1000):
            bundle = self.root / str(size)
            receipt = self.run_cli(bundle, size)
            self.run_cli(bundle, size, verify=True)
            manifest = json.loads((bundle / "manifest.json").read_bytes())
            self.assertEqual(receipt["snapshot_sha256"], manifest["snapshot_sha256"])
            self.assertEqual(len(manifest["documents"]), size)
            self.assertEqual(manifest["version"], 1)
            self.assertEqual(receipt["seed"], manifest["seed"])
            paths = {}
            for entry in manifest["documents"]:
                path = entry["path"]
                self.assertEqual(path, f"wiki/{entry['id']}.md")
                self.assertRegex(entry["id"], r"^[0-9a-f]{16}$")
                raw = (bundle / "snapshot" / path).read_bytes()
                self.assertEqual(digest(raw), entry["sha256"])
                paths[path] = entry["sha256"]
            self.assertEqual(len(set(paths.values())), size)
            self.assertLessEqual(previous.items(), paths.items())
            previous = paths
            again = self.root / f"again-{size}"
            self.run_cli(again, size)
            def contents(directory):
                return {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}
            self.assertEqual(contents(bundle), contents(again))
            pinned = json.loads((DATA / "checksums.json").read_bytes())
            self.assertEqual(pinned[str(size)], digest((bundle / "manifest.json").read_bytes()))
        for file in ("development.jsonl", "held_out.jsonl", "judgments.jsonl"):
            self.assertEqual((self.root / "100" / file).read_bytes(), (self.root / "1000" / file).read_bytes())

    def test_questions_are_balanced_and_disjoint_by_topic_with_exact_utf8_evidence(self):
        bundle = self.root / "example"
        self.run_cli(bundle)
        questions = {}
        splits = {}
        for split in ("development", "held_out"):
            subset = read_rows(bundle / f"{split}.jsonl")
            self.assertEqual(len(subset), 30)
            for item in subset:
                self.assertEqual(set(item), {"id", "query"})
                questions[item["id"]] = item["query"]
                splits[item["id"]] = split
        self.assertEqual(len(questions), 60)
        self.assertEqual(len({text.casefold().strip() for text in questions.values()}), 60)
        judgments = read_rows(bundle / "judgments.jsonl")
        self.assertEqual(len(judgments), 60)
        self.assertEqual({item["id"] for item in judgments}, set(questions))
        topics = {"development": set(), "held_out": set()}
        categories = Counter()
        for row in judgments:
            self.assertEqual(row["split"], splits[row["id"]])
            topics[row["split"]].add(row["topic"])
            category = row["category"]
            categories[row["split"], category] += 1
            self.assertEqual(row["reference_date"], "2025-09-30")
            if category in {"superseded", "unanswerable"}:
                self.assertTrue(row["reason"])
            if category == "multilingual":
                self.assertNotEqual(row["language"], "en")
            expected = {"unanswerable": 0, "multi_page": 2}.get(category, 1)
            self.assertEqual(len(set(row["expected_paths"])), expected)
            self.assertEqual(len(row["evidence"]), expected)
            paths = []
            for span in row["evidence"]:
                path = f"wiki/{span['document_id']}.md"
                paths.append(path)
                data = (bundle / "snapshot" / path).read_bytes()
                self.assertGreater(span["end_byte"], span["start_byte"])
                self.assertEqual(data[span["start_byte"]:span["end_byte"]].decode(), span["quote"])
                needle = span["quote"].encode()
                offsets = [i for i in range(len(data)) if data.startswith(needle, i)]
                self.assertEqual(offsets, [span["start_byte"]])
            self.assertCountEqual(paths, row["expected_paths"])
        self.assertTrue(topics["development"].isdisjoint(topics["held_out"]))
        self.assertEqual(categories, Counter({
            (split, key): 5 for split in topics
            for key in ("exact", "paraphrase", "multilingual", "multi_page", "superseded", "unanswerable")
        }))

    def test_only_markdown_is_indexable(self):
        bundle = self.root / "clean"
        self.run_cli(bundle, 1000)
        pages = [p for p in (bundle / "snapshot").rglob("*") if p.is_file()]
        self.assertEqual(len(pages), 1000)
        self.assertTrue(all(p.suffix == ".md" and p.parent == bundle / "snapshot/wiki" for p in pages))
        indexed = "\n".join(p.read_text(encoding="utf-8") for p in pages)
        for text in ("expected_paths", "reference_date", "held_out", "start_byte", "document_id"):
            self.assertNotIn(text, indexed)
        for split in ("development", "held_out"):
            for row in read_rows(bundle / f"{split}.jsonl"):
                self.assertNotIn(row["query"], indexed)
                self.assertNotIn(row["id"], indexed)

    def test_published_query_ids_and_positions_do_not_encode_the_label_cycle(self):
        from scripts.build_retrieval_corpus import build_files

        payloads = build_files(100)
        labels = {r["id"]: r["category"] for r in map(json.loads, payloads["judgments.jsonl"].splitlines())}
        for split in ("development", "held_out"):
            order = [row["id"] for row in map(json.loads, payloads[f"{split}.jsonl"].splitlines())]
            for identifier in order:
                self.assertRegex(identifier, r"^q-[0-9a-f]{16}$")
            # The source groups each topic in the same order. Exposing that order
            # would identify the negative control by position alone.
            for offset in range(6):
                self.assertGreater(len({labels[key] for key in order[offset::6]}), 1)

    def test_temporal_evidence_includes_the_effective_year(self):
        from scripts.build_retrieval_corpus import build_files

        rows = map(json.loads, build_files(100)["judgments.jsonl"].splitlines())
        for row in rows:
            if row["category"] == "superseded":
                self.assertIn("2025", row["evidence"][0]["quote"])

    def test_query_canary_changes_only_scoring_inputs_and_breaks_the_freeze(self):
        from scripts.build_retrieval_corpus import build_files, frozen_files

        data = self.root / "v1"
        shutil.copytree(DATA, data)
        before = frozen_files(100, data)
        questions = read_rows(data / "questions.jsonl")
        questions[0]["query"] = "PRIVATE-CANARY"
        (data / "questions.jsonl").write_text("".join(json.dumps(row) + "\n" for row in questions))
        after = build_files(100, data)
        self.assertIn(b"PRIVATE-CANARY", after["development.jsonl"])
        self.assertEqual({name for name in before if before[name] != after[name]},
                         {"development.jsonl", "manifest.json"})
        with self.assertRaises(ValueError):
            frozen_files(100, data)

    def test_bad_evidence_or_topic_overlap_is_rejected_before_freezing(self):
        from scripts.build_retrieval_corpus import build_files

        data = self.root / "v1"
        shutil.copytree(DATA, data)
        for change in ({"evidence": {"glasswing-press": "absent text"}}, {"split": "held_out"}):
            questions = read_rows(DATA / "questions.jsonl")
            questions[0].update(change)
            (data / "questions.jsonl").write_text("".join(json.dumps(row) + "\n" for row in questions))
            with self.subTest(change=change), self.assertRaises(ValueError):
                build_files(100, data)

    def test_overlapping_occurrences_make_a_quote_ambiguous(self):
        from scripts.build_retrieval_corpus import build_files

        data = self.root / "v1"
        shutil.copytree(DATA, data)
        notes = read_rows(data / "notes.jsonl")
        questions = read_rows(data / "questions.jsonl")
        for body, quote in (("banana", "ana"), ("ёжёжёж", "ёжёж")):
            notes[0]["body"] = body
            questions[0]["evidence"] = {notes[0]["key"]: quote}
            for filename, rows in (("notes.jsonl", notes), ("questions.jsonl", questions)):
                (data / filename).write_text("".join(json.dumps(row) + "\n" for row in rows))
            with self.subTest(quote=quote), self.assertRaisesRegex(ValueError, "ambiguous evidence"):
                build_files(100, data)

    def test_verification_fails_for_edits_extras_and_symlinks_without_disclosing_content(self):
        bundle = self.root / "check"
        self.run_cli(bundle)
        rogue = bundle / "snapshot/wiki/PRIVATE-CANARY.md"
        rogue.write_text("PRIVATE-CANARY")
        self.run_cli(bundle, verify=True, success=False)
        rogue.unlink()
        path = next((bundle / "snapshot/wiki").glob("*.md"))
        copy = self.root / "outside"
        path.rename(copy)
        path.symlink_to(copy)
        self.run_cli(bundle, verify=True, success=False)
        path.unlink()
        path.write_text("PRIVATE-CANARY")
        self.run_cli(bundle, verify=True, success=False)
        self.assertEqual(path.read_text(), "PRIVATE-CANARY")
        copy.replace(path)
        (bundle / "judgments.jsonl").write_text("PRIVATE-CANARY")
        self.run_cli(bundle, verify=True, success=False)

    def test_build_refuses_existing_output_and_unknown_sizes(self):
        self.run_cli(self.root / "valid")
        output = self.root / "existing"
        output.mkdir()
        marker = output / "README"
        marker.write_text("PRIVATE-CANARY")
        self.run_cli(output, success=False)
        self.assertEqual(list(output.iterdir()), [marker])
        self.assertEqual(marker.read_text(), "PRIVATE-CANARY")
        link = self.root / "linked"
        link.symlink_to(output)
        self.run_cli(link, success=False)
        self.assertTrue(link.is_symlink())
        self.run_cli(self.root / "other", 101, success=False)
        self.assertFalse((self.root / "other").exists())
