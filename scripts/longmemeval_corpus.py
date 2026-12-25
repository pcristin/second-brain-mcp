#!/usr/bin/env python3
"""Audit the pinned LongMemEval-S file and stream isolated Markdown histories offline."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
from typing import BinaryIO, Iterator


REVISION = "98d7416c24c778c2fee6e6f3006e7a073259d48f"
SHA256 = "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442"
SIZE = 277383467
FORMAT = "longmemeval-s-markdown-v1"


def parse_rows(source: BinaryIO) -> Iterator[dict]:
    """Read the pinned four-space JSON array one history at a time.

    Only the verified release is supported. Its object boundaries always
    occupy their own lines. Embedded newlines in strings are JSON escapes.
    """
    if source.readline() != b"[\n":
        raise ValueError("unexpected array header")
    while True:
        if source.readline() != b"    {\n":
            raise ValueError("missing history")
        block = bytearray(b"{")
        for line in source:
            if line in (b"    },\n", b"    }\n"):
                block.extend(b"}")
                yield json.loads(block)
                if line == b"    }\n":
                    if source.read().strip() != b"]":
                        raise ValueError("invalid array end")
                    return
                break
            block.extend(line)
        else:
            raise ValueError("incomplete history")


def opaque(value: str) -> str:
    return hashlib.sha256(f"{FORMAT}/{value}".encode()).hexdigest()[:16]


def render_history(row: dict) -> tuple[dict[str, bytes], dict]:
    """Return one wiki and one scoring record. Index only the first value."""
    qid = row["question_id"]
    abstention = qid.endswith("_abs")
    # Upstream flat retrieval uses only the question. Keep the as-of
    # date separate so a reader can resolve relative dates afterwards.
    reference_date = row.get("question_date")
    if not isinstance(reference_date, str) or not reference_date.strip():
        raise ValueError("missing question date")
    documents = {}
    paths = defaultdict(list)
    sessions = zip(row["haystack_dates"], row["haystack_session_ids"], row["haystack_sessions"], strict=True)
    for i, (date, sid, turns) in enumerate(sessions):
        # The upstream IDs can encode relevance and occasionally recur.
        # Preserve distinct dated occurrences, including repeated filler.
        path = f"wiki/{opaque(f'session/{i}/{date}')}.md"
        if path in documents or not turns:
            raise ValueError("duplicate path or empty session")
        lines = [f"# Conversation on {date}"]
        for turn in turns:
            if turn["role"] not in ("user", "assistant") or not isinstance(turn["content"], str):
                raise ValueError("invalid dialogue turn")
            lines.append(f"{turn['role'].capitalize()}: {turn['content']}")
        # Text-mode and byte-mode readers should see identical line endings.
        documents[path] = ("\n\n".join(lines) + "\n").replace("\r\n", "\n").encode("utf-8")
        paths[sid].append(path)

    # The _abs variants keep source session references even though the
    # requested fact is absent. They measure returns on negative controls.
    gold = [] if abstention else row["answer_session_ids"]
    if not documents or not row["question"].strip() or (not gold and not abstention):
        raise ValueError("missing history, question or evidence")
    if len(set(gold)) != len(gold) or any(len(paths[sid]) != 1 for sid in gold):
        raise ValueError("absent or ambiguous evidence session")
    return documents, {
        "id": "q-" + opaque(qid), "topic": opaque(qid.removesuffix("_abs")),
        "category": "abstention" if abstention else row["question_type"],
        "reference_date": reference_date, "query": row["question"],
        "expected_paths": [paths[sid][0] for sid in gold],
    }


def histories(source: Path) -> Iterator[tuple[dict[str, bytes], dict]]:
    """Yield all 500 histories from the local release. No download or model calls."""
    if not source.is_file() or source.stat().st_size != SIZE:
        raise ValueError("unexpected source size")
    seen = set()
    with source.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
            raise ValueError("source digest mismatch")
        stream.seek(0)
        for row in parse_rows(stream):
            documents, case = render_history(row)
            if case["id"] in seen:
                raise ValueError("duplicate question ID")
            seen.add(case["id"])
            yield documents, case
    if len(seen) != 500:
        raise ValueError("incomplete benchmark")


def add_history(digest, question_id: str, documents: dict[str, bytes]) -> None:
    """Commit to the order of histories and each session's path and contents."""
    for path, raw in sorted(documents.items()):
        digest.update(f"{question_id}/{path} {hashlib.sha256(raw).hexdigest()}\n".encode())


def audit(source: Path) -> dict:
    subjects = set()
    categories = Counter()
    required = Counter()
    sessions = 0
    digest = hashlib.sha256()
    for documents, case in histories(source):
        subjects.add(case["topic"])
        categories[case["category"]] += 1
        required[len(case["expected_paths"])] += 1
        sessions += len(documents)
        add_history(digest, case["id"], documents)
    return {
        "format": FORMAT, "revision": REVISION, "source_sha256": SHA256,
        "questions": sum(categories.values()), "families": len(subjects), "sessions": sessions,
        "categories": categories, "required_sessions": required, "snapshot_sha256": digest.hexdigest(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="local copy of longmemeval_s_cleaned.json")
    args = parser.parse_args()
    try:
        print(json.dumps(audit(args.source), sort_keys=True))
    except (OSError, KeyError, ValueError, TypeError):
        parser.error("could not verify LongMemEval-S. Check the pinned revision and digest.")


if __name__ == "__main__":
    main()
