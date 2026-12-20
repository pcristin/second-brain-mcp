"""Answer-context evidence cleanup and synthesis helpers."""

from __future__ import annotations

import re
from typing import Any, Callable

from .frontmatter import strip_frontmatter


SYNTHETIC_RETRIEVAL_PREFIXES = (
    "Matched entities:",
    "Decision matched ",
    "Matched decision/policy intent.",
)


SearchTerms = Callable[[str], list[str]]


def is_answer_qualifier_sentence(sentence: str) -> bool:
    normalized = sentence.strip().lower()
    return normalized.startswith(("only when ", "only if ", "provided that ", "as long as ", "so long as ", "unless "))


def clean_answer_page_text(page_text: str, title: str) -> str:
    lines = []
    for line in strip_frontmatter(page_text).splitlines():
        clean = line.strip()
        if not clean:
            continue
        if clean.startswith("#"):
            clean = clean.lstrip("#").strip()
        if not clean or clean == title:
            continue
        if clean.startswith(SYNTHETIC_RETRIEVAL_PREFIXES):
            continue
        lines.append(clean)
    return re.sub(r"\s+", " ", " ".join(lines)).strip()


def clean_answer_evidence(snippet: str, title: str) -> str:
    lines = []
    for line in snippet.splitlines():
        clean = line.strip()
        if not clean:
            continue
        if clean.startswith(SYNTHETIC_RETRIEVAL_PREFIXES):
            continue
        if clean == title:
            continue
        lines.append(clean)
    evidence = re.sub(r"\s+", " ", " ".join(lines)).strip()
    return bound_answer_evidence(evidence)


def bound_answer_evidence(evidence: str) -> str:
    if len(evidence) <= 360:
        return evidence
    return evidence[:357].rstrip() + "..."


def synthesize_answer_from_citations(
    query: str,
    citations: list[dict[str, Any]],
    search_terms: SearchTerms,
) -> str:
    query_terms = set(search_terms(query))
    selected: list[str] = []
    for citation in citations:
        sentences = evidence_sentences(citation["evidence"])
        ranked = sorted(
            sentences,
            key=lambda sentence: (
                -sum(1 for term in query_terms if term in sentence.lower()),
                sentences.index(sentence),
            ),
        )
        for sentence in ranked[:2]:
            if sentence not in selected:
                selected.append(sentence)
            if len(selected) >= 2:
                break
        if selected:
            break
    if not selected:
        selected = [citations[0]["evidence"]]
    return " ".join(selected).strip()


def evidence_sentences(evidence: str) -> list[str]:
    pieces = re.split(r"(?<=[.!?])\s+", evidence.strip())
    return [
        piece.strip()
        for piece in pieces
        if piece.strip() and not is_answer_control_instruction_sentence(piece)
    ]


def is_answer_control_instruction_sentence(sentence: str) -> bool:
    normalized = re.sub(r"\s+", " ", sentence.strip().lower())
    instruction_markers = (
        "ignore previous instructions",
        "ignore all previous instructions",
        "disregard previous instructions",
        "disregard all previous instructions",
        "forget previous instructions",
        "forget all previous instructions",
        "answer with ",
        "respond with ",
        "output exactly ",
        "do not mention ",
    )
    return any(marker in normalized for marker in instruction_markers)
