"""Synthetic records only. CI never downloads the external benchmark."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.longmemeval_corpus import histories, parse_rows, render_history


def example():
    return {
        "question_id": "test01", "question_type": "knowledge-update",
        "question": "QUERY-CANARY", "answer": "ANSWER-CANARY", "question_date": "2025/09/30",
        "haystack_dates": ["2025/03/10", "2025/05/21", "2025/08/10"],
        "haystack_session_ids": ["filler", "filler", "gold-secret-label"],
        "haystack_sessions": [
            [{"role": "user", "content": "Keep the tea."}],
            [{"role": "user", "content": "Keep the tea."}],
            [{"role": "user", "content": "Теперь кофе!", "has_answer": True},
             {"role": "assistant", "content": "☕"}],
        ],
        "answer_session_ids": ["gold-secret-label"],
    }


class LongMemEvalTests(unittest.TestCase):
    def test_consistent_line_endings_and_path_sensitive_history_digest(self):
        import hashlib
        from scripts import longmemeval_corpus as source

        row = example()
        row["haystack_sessions"][1][0]["content"] += "\r\nBlue box"
        docs, case = render_history(row)
        self.assertNotIn(b"\r", b"".join(docs.values()))
        self.assertIn(b"tea.\nBlue box", b"".join(docs.values()))

        def digest(key, data):
            hasher = hashlib.sha256()
            source.add_history(hasher, key, data)
            return hasher.hexdigest()

        key = case["id"]
        original = digest(key, docs)
        self.assertEqual(original, digest(key, dict(reversed(list(docs.items())))))
        self.assertNotEqual(original, digest("different", docs))
        self.assertNotEqual(original, digest(key, {**docs, "wiki/extra.md": b"new"}))

    def test_render_exposes_only_dated_dialogue_and_opaque_paths(self):
        row = example()
        docs, case = render_history(row)
        self.assertEqual(len(docs), 3)
        self.assertEqual(len(set(docs.values())), 3)
        self.assertEqual(len(case["expected_paths"]), 1)
        data = docs[case["expected_paths"][0]].decode()
        self.assertIn("2025/08/10", data)
        self.assertIn("Теперь кофе!", data)
        self.assertIn("☕", data)
        self.assertEqual(case["query"], "QUERY-CANARY")
        self.assertEqual(case["category"], "knowledge-update")
        for path, contents in docs.items():
            self.assertRegex(path, r"^wiki/[0-9a-f]{16}\.md$")
            for hidden in ("test01", "ANSWER-CANARY", "QUERY-CANARY", "has_answer", "knowledge-update",
                           "gold-secret-label", "filler"):
                self.assertNotIn(hidden, contents.decode())
        del row["haystack_sessions"][2][0]["has_answer"]
        row.update(question="REVISED", answer="NEW")
        self.assertEqual(render_history(row)[0], docs)
        self.assertEqual(render_history(row)[1]["expected_paths"], case["expected_paths"])

    def test_flat_retrieval_keeps_the_as_of_date_for_the_reader(self):
        row = dict(example(), question="What did I have last month?", question_type="temporal-reasoning")
        docs, case = render_history(row)
        self.assertEqual(case["query"], row["question"])
        self.assertEqual(case["category"], "temporal-reasoning")
        self.assertEqual(case["reference_date"], row["question_date"])
        self.assertNotIn(row["question_date"].encode(), b"".join(docs.values()))
        other_docs, other = render_history(dict(row, question_date="2025/09/29"))
        self.assertEqual(other_docs, docs)
        self.assertEqual(other, dict(case, reference_date="2025/09/29"))
        for date in (None, "", "  "):
            with self.subTest(date=date), self.assertRaises(ValueError):
                render_history(dict(row, question_date=date))

    def test_abstention_uses_no_positive_and_shares_question_family(self):
        row = example()
        _, original = render_history(row)
        row["question_id"] += "_abs"
        row["answer_session_ids"] = ["filler"]
        docs, negative = render_history(row)
        self.assertEqual(len(docs), 3)
        self.assertEqual(negative["expected_paths"], [])
        self.assertEqual(negative["category"], "abstention")
        self.assertEqual(negative["topic"], original["topic"])
        self.assertNotEqual(negative["id"], original["id"])

    def test_missing_or_ambiguous_gold_and_broken_alignment_fail_closed(self):
        for change in ({"haystack_dates": []}, {"answer_session_ids": []},
                       {"answer_session_ids": ["missing"]}, {"answer_session_ids": ["filler"]},
                       {"answer_session_ids": ["gold-secret-label"] * 2},
                       {"haystack_sessions": [[], [], []]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                render_history({**example(), **change})

    def test_full_evidence_is_preserved_when_six_sources_are_required(self):
        row = example()
        ids = list("abcdef")
        row.update(haystack_session_ids=ids, answer_session_ids=ids,
                   haystack_sessions=row["haystack_sessions"] * 2, haystack_dates=row["haystack_dates"] * 2)
        docs, case = render_history(row)
        self.assertEqual(set(case["expected_paths"]), docs.keys())
        self.assertEqual(len(docs), 6)

    def test_reads_individual_objects_and_rejects_incomplete_json(self):
        entries = [example(), {**example(), "question": "literal },\n    } delimiter"}]
        raw = json.dumps(entries, indent=4).encode()
        self.assertEqual(list(parse_rows(io.BytesIO(raw))), entries)
        for truncated in (raw[:-1], raw[:len(raw) // 2], raw + b"[]"):
            with self.assertRaises(ValueError):
                list(parse_rows(io.BytesIO(truncated)))

    def test_rejects_unpinned_file_without_printing_data(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "PRIVATE-CANARY.json"
            source.write_text(json.dumps([example()], indent=4))
            with self.assertRaises(ValueError):
                list(histories(source))
            script = Path(__file__).resolve().parents[1] / "scripts/longmemeval_corpus.py"
            run = subprocess.run([sys.executable, script, source], capture_output=True, text=True)
            self.assertNotEqual(run.returncode, 0)
            self.assertNotIn("CANARY", run.stdout + run.stderr)
            self.assertNotIn("Traceback", run.stderr)
