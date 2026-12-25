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
EXCERPT_SIZE = 400
SIZES = (100, 1000)
SPLITS = ("development", "held_out")
CATEGORIES = ("exact", "paraphrase", "multilingual", "multi_page", "superseded", "unanswerable")
LANGUAGES = ("de", "es", "fr", "ru")
DOMAINS = ("archive", "arts", "civic", "design", "home", "nature", "office", "school", "software", "travel")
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


def unique_members(pairs: list[tuple[str, object]]) -> dict:
    """Catch duplicate JSON members, including repeated sources inside evidence."""
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("duplicate JSON member")
    return row


def records(path: Path, *, strict: bool = False) -> Iterator[dict]:
    for line in path.read_bytes().splitlines():
        row = json.loads(line, object_pairs_hook=unique_members if strict else None)
        if strict and not isinstance(row, dict):
            raise ValueError("expected a JSON object")
        yield row


def nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_question(row: dict) -> None:
    """Check a v2 label before deriving its ID or interpreting its evidence."""
    fields = {"id", "topic", "domain", "split", "category", "language", "query"}
    if row.get("category") in ("superseded", "unanswerable"):
        fields.add("reason")
    if row.get("category") == "superseded":
        fields.add("period")
    if row.keys() != fields | {"evidence"} or not all(nonblank(row[k]) for k in fields):
        raise ValueError("invalid question fields")
    evidence = row["evidence"]
    if not isinstance(evidence, dict) or not all(nonblank(k) and nonblank(v) for k, v in evidence.items()):
        raise ValueError("invalid evidence object")


def source_rows(data: Path, kind: str, version: int) -> Iterator[dict]:
    if version == 1:
        yield from records(data / f"{kind}.jsonl")
        return
    for domain in DOMAINS:
        rows = list(records(data / kind / f"{domain}.jsonl", strict=True))
        if len(rows) != (100 if kind == "notes" else 72):
            raise ValueError("incomplete benchmark domain")
        splits = {f"{domain}{i:02d}": "development" if i <= 2 else "held_out" for i in range(1, 13)}
        if kind == "notes":
            for row in rows:
                if row.keys() != {"note_id", "title", "body"} or not all(map(nonblank, row.values())):
                    raise ValueError("invalid note fields")
            groups = Counter(r["note_id"].partition("-")[0] for r in rows)
            if groups != {domain: 4, **{topic: 8 for topic in splits}}:
                raise ValueError("unbalanced topic notes")
        for row in rows:
            if kind == "questions":
                topic = row.get("topic")
                if not nonblank(topic) or topic not in splits or row.get("split") != splits[topic]:
                    raise ValueError("unexpected question topic or split")
                if "domain" in row:
                    raise ValueError("domain is defined by the file")
                row["domain"] = domain
            yield row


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


def pages(size: int, data: Path, *, version: int = VERSION) -> dict[str, tuple[str, bytes]]:
    """Render only authored notes and distractors. No input here depends on a question."""
    if version not in (1, 2) or size not in SIZES or (version == 2 and size != 1000):
        raise ValueError("unsupported corpus version or size")
    notes = list(source_rows(data, "notes", version))
    if version == 2:
        for field in ("title", "body"):
            values = {" ".join(note[field].casefold().split()) for note in notes}
            if "" in values or len(values) != len(notes):
                raise ValueError("empty or repeated note text")
    if version == 1 and size == 1000:
        notes.extend(other_towns(data))
    result = {}
    ids = set()
    for note in notes:
        key = note["note_id" if version == 2 else "key"]
        doc_id = digest(f"{version}/{SEED}/{key}".encode())[:16]
        if doc_id in ids:
            raise ValueError("duplicate document ID")
        ids.add(doc_id)
        body = f"# {note['title']}\n\n{note['body']}\n".encode("utf-8")
        result[key] = (doc_id, body)
    if len(result) != size:
        raise ValueError("wrong document count")
    return result


def validate_design(judgments: list[dict]) -> None:
    """Check v2 strata before pinning a new manifest."""
    distribution = Counter((r["domain"], r["language"]) for r in judgments if r["category"] == "multilingual")
    if distribution != {(domain, language): 3 for domain in DOMAINS for language in LANGUAGES}:
        raise ValueError("unbalanced languages within domains")
    for split, n in zip(SPLITS, (20, 100), strict=True):
        rows = [row for row in judgments if row["split"] == split]
        languages = Counter(row["language"] for row in rows if row["category"] == "multilingual")
        periods = Counter((row["domain"], row["period"]) for row in rows if row["category"] == "superseded")
        if languages != {language: n // 4 for language in LANGUAGES}:
            raise ValueError("unbalanced multilingual questions")
        if periods != {(domain, period): n // 20 for domain in DOMAINS for period in ("earlier", "later")}:
            raise ValueError("unbalanced dated questions")


def note_lengths(documents: dict[str, tuple[str, bytes]]) -> dict[str, str]:
    """Measure full Unicode pages, keeping all eight notes of each project together."""
    by_project = {}
    for key, (_, raw) in documents.items():
        topic = key.partition("-")[0]
        length = "long" if len(raw.decode()) > EXCERPT_SIZE else "short"
        if by_project.setdefault(topic, length) != length:
            raise ValueError("mixed note lengths within project")
    return by_project


def scoring_files(data: Path, documents: dict[str, tuple[str, bytes]], *, version: int = VERSION) -> dict[str, bytes]:
    """Validate the topic split and locate the independently authored quotes."""
    queries = {split: [] for split in SPLITS}
    judgments = []
    topics = {}
    seen_ids = set()
    seen_texts = set()
    used_sources = set()
    counts = Counter()
    lengths = note_lengths(documents) if version == 2 else {}
    for row in source_rows(data, "questions", version):
        if version == 2:
            validate_question(row)
            if used_sources.intersection(row["evidence"]):
                raise ValueError("evidence source reused across questions")
            used_sources.update(row["evidence"])
        # Source rows group the same six categories by topic. Keep that
        # ordering out of both the query IDs and the order sent to a runner.
        question_id = "q-" + digest(f"{version}/{SEED}/{row['id']}".encode())[:16]
        query = row["query"]
        topic, split, category = row["topic"], row["split"], row["category"]
        normalized = " ".join(query.casefold().split())
        if not normalized or question_id in seen_ids or normalized in seen_texts:
            raise ValueError("empty or duplicate question")
        seen_ids.add(question_id)
        seen_texts.add(normalized)
        if split not in SPLITS or topics.setdefault(topic, split) != split:
            raise ValueError("invalid topic split")
        if row.get("language") not in (LANGUAGES if category == "multilingual" else ("en",)):
            raise ValueError("unsupported question language")
        counts[split, topic, category] += 1
        queries[split].append({"id": question_id, "query": query})

        required = {"multi_page": 2, "unanswerable": 0}.get(category, 1)
        if len(row["evidence"]) != required:
            raise ValueError("wrong number of required documents")
        if category in ("superseded", "unanswerable") and not row.get("reason"):
            raise ValueError("missing rationale")
        spans = []
        position = "early"
        for key, quote in row["evidence"].items():
            if not key.startswith(topic + "-") or key not in documents:
                raise ValueError("evidence outside question topic")
            doc_id, raw = documents[key]
            needle = quote.encode("utf-8")
            # Comparing first and last offsets catches overlapping matches too.
            start = raw.find(needle)
            if not quote.strip() or start < 0 or start != raw.rfind(needle):
                raise ValueError("missing or ambiguous evidence")
            if version == 2:
                title, body = raw.decode().split("\n\n", 1)
                if quote not in body:
                    raise ValueError("evidence must occur in the body")
                if category == "exact" and title.removeprefix("# ") not in query:
                    raise ValueError("exact question must include the whole title")
                offset = len(raw[:start].decode())
                if offset >= EXCERPT_SIZE:
                    position = "late"
                elif offset + len(quote) > EXCERPT_SIZE:
                    raise ValueError("evidence crosses the excerpt boundary")
            spans.append({"document_id": doc_id, "start_byte": start,
                          "end_byte": start + len(needle), "quote": quote})
        if version == 2:
            # JSON object member order carries no relevance information.
            # Keep the published v1 byte order for existing consumers.
            spans.sort(key=lambda span: span["document_id"])
        judgments.append({
            "id": question_id, "topic": topic, "split": split, "category": category,
            "language": row["language"], "reference_date": "2025-09-30",
            "expected_paths": [f"wiki/{s['document_id']}.md" for s in spans],
            "evidence": spans, "reason": row.get("reason", ""),
        })
        if version == 2:
            judgments[-1]["domain"] = row["domain"]
            judgments[-1]["note_length"] = lengths[topic]
            if spans and lengths[topic] == "long":
                # For a multi-page request, one late passage puts the
                # whole question in the late-evidence group.
                judgments[-1]["evidence_position"] = position
            if category == "superseded":
                judgments[-1]["period"] = row["period"]
    expected = {(split, topic, category): 1 for topic, split in topics.items() for category in CATEGORIES}
    balance = (5, 5) if version == 1 else (20, 100)
    if Counter(topics.values()) != dict(zip(SPLITS, balance, strict=True)) or counts != expected:
        raise ValueError("unbalanced question set")
    if version == 2:
        validate_design(judgments)
    return {
        f"{name}.jsonl": b"".join(encode(row) for row in sorted(rows, key=lambda row: row["id"]))
        for name, rows in {"judgments": judgments, **queries}.items()
    }


def build_files(size: int, data: Path | None = None, *, version: int = VERSION) -> dict[str, bytes]:
    data = data or DATA.parent / f"v{version}"
    documents = pages(size, data, version=version)
    index = []
    files = {}
    for doc_id, raw in sorted(documents.values()):
        path = f"wiki/{doc_id}.md"
        files[f"snapshot/{path}"] = raw
        index.append({"id": doc_id, "path": path, "sha256": digest(raw)})
    labels = scoring_files(data, documents, version=version)
    files.update(labels)
    files["manifest.json"] = encode({
        "version": version, "seed": SEED, "size": size, "documents": index,
        "snapshot_sha256": digest(b"".join(encode(entry) for entry in index)),
        "scoring_sha256": {name: digest(content) for name, content in labels.items()},
    })
    return files


def frozen_files(size: int, data: Path | None = None, *, version: int = VERSION) -> dict[str, bytes]:
    data = data or DATA.parent / f"v{version}"
    files = build_files(size, data, version=version)
    expected = json.loads((data / "checksums.json").read_bytes())[str(size)]
    if digest(files["manifest.json"]) != expected:
        raise ValueError("corpus differs from the frozen version")
    return files


def verify(output: Path, files: dict[str, bytes]) -> None:
    """Require the frozen tree, rejecting symbolic links without printing unexpected content."""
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
    parser.add_argument("--version", type=int, choices=(1, 2), default=VERSION,
                        help="1 for smoke tests (default), 2 for the 1,000-page benchmark")
    parser.add_argument("--size", type=int, choices=SIZES)
    parser.add_argument("--verify", action="store_true", help="check the complete bundle without writing")
    args = parser.parse_args()
    try:
        size = args.size or (1000 if args.version == 2 else 100)
        files = frozen_files(size, version=args.version)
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
