#!/usr/bin/env python3
"""Build or verify a frozen Markdown corpus and its separate retrieval judgments."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from typing import Iterator


DATA = Path(__file__).resolve().parents[1] / "benchmarks/retrieval/v1"
VERSION = 1
SEED = 2837
SIZES = (100, 1000)
SPLITS = ("development", "held_out")
CATEGORIES = ("exact", "paraphrase", "multilingual", "multi_page", "superseded", "unanswerable")
TOWNS = (
    "Alder Hill", "Birch Port", "Cloud Bank", "Dove Park", "Elm Hollow", "Fern Reach",
    "Gull End", "Hazel Vale", "Ivy Cove", "Jetty Hill", "Kite Cross", "Lilac Glen",
    "Maple Wick", "Nettle Bay", "Otter Wells", "Pebble Court", "Quartz Mill", "Reed Ford",
    "Spruce Bend", "Thistle Heath", "Umber Pier", "Verdant Key", "Wren Gate", "Yarrow Hill",
    "Zinnia Lake", "Brook Rise", "Flint Row", "Gorse Mere", "Lime Creek", "Oak Spire",
)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode(record: dict) -> bytes:
    text = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return (text + "\n").encode("utf-8")


def records(path: Path) -> Iterator[dict]:
    for line in path.read_bytes().splitlines():
        yield json.loads(line)


def other_towns(data: Path) -> Iterator[dict]:
    """Thirty neighbouring towns with overlapping vocabulary and different policies."""
    for template in records(data / "other_towns.jsonl"):
        for town in TOWNS:
            key = f"{town}-{template['key']}"
            draw = hashlib.sha256(f"{SEED}/{key}".encode()).digest()
            body = template["body"].format(
                colour=("red", "white", "blue", "black", "orange", "purple", "yellow", "green")[draw[0] % 8],
                place=("clock tower", "kiosk", "orchard", "east gate", "boathouse", "mill")[draw[1] % 6],
                day=("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")[draw[2] % 5],
                time=f"{9 + draw[3] % 10:02d}:{15 * (draw[4] % 4):02d}",
                count=10 + 5 * (draw[5] % 8),
            )
            yield {"key": key, "title": f"{town} {template['title']}", "body": body}


def pages(size: int, data: Path) -> dict[str, tuple[str, bytes]]:
    """Render only authored notes and distractors. No input here depends on a question."""
    if size not in SIZES:
        raise ValueError("unsupported size")
    notes = list(records(data / "notes.jsonl"))
    if size == 1000:
        notes.extend(other_towns(data))
    result = {}
    ids = set()
    for note in notes:
        key = note["key"]
        doc_id = digest(f"{VERSION}/{SEED}/{key}".encode())[:16]
        if doc_id in ids:
            raise ValueError("duplicate document ID")
        ids.add(doc_id)
        body = f"# {note['title']}\n\n{note['body']}\n".encode("utf-8")
        result[key] = (doc_id, body)
    if len(result) != size:
        raise ValueError("wrong document count")
    return result


def scoring_files(data: Path, documents: dict[str, tuple[str, bytes]]) -> dict[str, bytes]:
    """Validate the topic split and locate the independently authored quotes."""
    queries = {split: [] for split in SPLITS}
    judgments = []
    topics = {}
    seen_ids = set()
    seen_texts = set()
    counts = Counter()
    for row in records(data / "questions.jsonl"):
        # Source rows group the same six categories by topic. Keep that
        # ordering out of both the query IDs and the order sent to a runner.
        question_id = "q-" + digest(f"{VERSION}/{SEED}/{row['id']}".encode())[:16]
        query = row["query"]
        topic, split, category = row["topic"], row["split"], row["category"]
        normalized = " ".join(query.casefold().split())
        if not normalized or question_id in seen_ids or normalized in seen_texts:
            raise ValueError("empty or duplicate question")
        seen_ids.add(question_id)
        seen_texts.add(normalized)
        if split not in SPLITS or topics.setdefault(topic, split) != split:
            raise ValueError("invalid topic split")
        if category == "multilingual" and row.get("language") not in ("de", "es", "fr", "ru"):
            raise ValueError("unsupported multilingual question language")
        counts[split, topic, category] += 1
        queries[split].append({"id": question_id, "query": query})

        required = {"multi_page": 2, "unanswerable": 0}.get(category, 1)
        if len(row["evidence"]) != required:
            raise ValueError("wrong number of required documents")
        if category in ("superseded", "unanswerable") and not row.get("reason"):
            raise ValueError("missing rationale")
        spans = []
        for key, quote in row["evidence"].items():
            if not key.startswith(topic + "-") or key not in documents:
                raise ValueError("evidence outside question topic")
            doc_id, raw = documents[key]
            needle = quote.encode("utf-8")
            # Comparing first and last offsets catches overlapping matches too.
            start = raw.find(needle)
            if not quote.strip() or start < 0 or start != raw.rfind(needle):
                raise ValueError("missing or ambiguous evidence")
            spans.append({"document_id": doc_id, "start_byte": start,
                          "end_byte": start + len(needle), "quote": quote})
        judgments.append({
            "id": question_id, "topic": topic, "split": split, "category": category,
            "language": row["language"], "reference_date": "2025-09-30",
            "expected_paths": [f"wiki/{s['document_id']}.md" for s in spans],
            "evidence": spans, "reason": row.get("reason", ""),
        })
    expected = {(split, topic, category): 1 for topic, split in topics.items() for category in CATEGORIES}
    if Counter(topics.values()) != {split: 5 for split in SPLITS} or counts != expected:
        raise ValueError("unbalanced question set")
    return {
        f"{name}.jsonl": b"".join(encode(row) for row in sorted(rows, key=lambda row: row["id"]))
        for name, rows in {"judgments": judgments, **queries}.items()
    }


def build_files(size: int, data: Path = DATA) -> dict[str, bytes]:
    documents = pages(size, data)
    index = []
    files = {}
    for doc_id, raw in sorted(documents.values()):
        path = f"wiki/{doc_id}.md"
        files[f"snapshot/{path}"] = raw
        index.append({"id": doc_id, "path": path, "sha256": digest(raw)})
    labels = scoring_files(data, documents)
    files.update(labels)
    files["manifest.json"] = encode({
        "version": VERSION, "seed": SEED, "size": size, "documents": index,
        "snapshot_sha256": digest(b"".join(encode(entry) for entry in index)),
        "scoring_sha256": {name: digest(content) for name, content in labels.items()},
    })
    return files


def frozen_files(size: int, data: Path = DATA) -> dict[str, bytes]:
    files = build_files(size, data)
    expected = json.loads((data / "checksums.json").read_bytes())[str(size)]
    if digest(files["manifest.json"]) != expected:
        raise ValueError("corpus differs from the frozen version")
    return files


def verify(output: Path, files: dict[str, bytes]) -> None:
    """Require exactly the frozen tree. Never follow a link or print unexpected content."""
    if output.is_symlink() or not output.is_dir():
        raise ValueError("invalid output directory")
    if set(output.iterdir()) != {output / Path(name).parts[0] for name in files}:
        raise ValueError("unexpected top-level files")
    for folder in (output / "snapshot", output / "snapshot/wiki"):
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError("invalid snapshot directory")
    if list((output / "snapshot").iterdir()) != [output / "snapshot/wiki"]:
        raise ValueError("unexpected snapshot contents")
    if set((output / "snapshot/wiki").iterdir()) != {output / name for name in files if name.startswith("snapshot/")}:
        raise ValueError("unexpected Markdown files")
    for name, expected in files.items():
        path = output / name
        if (path.is_symlink() or not path.is_file() or path.stat().st_size != len(expected)
                or path.read_bytes() != expected):
            raise ValueError("bundle content mismatch")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory, or existing bundle with --verify")
    parser.add_argument("--size", type=int, choices=SIZES, default=100)
    parser.add_argument("--verify", action="store_true", help="check the complete bundle without writing")
    args = parser.parse_args()
    try:
        files = frozen_files(args.size)
        if not args.verify:
            args.output.mkdir()
            (args.output / "snapshot/wiki").mkdir(parents=True)
            for name, raw in files.items():
                with (args.output / name).open("xb") as out:
                    out.write(raw)
        verify(args.output, files)
    except FileExistsError:
        parser.error("output already exists. Choose a new directory or use --verify.")
    except (OSError, ValueError, KeyError, TypeError):
        parser.error("could not build or verify the frozen corpus. Check inputs and use a fresh directory.")
    manifest = json.loads(files["manifest.json"])
    print(json.dumps({key: manifest[key] for key in ("version", "seed", "size", "snapshot_sha256")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
