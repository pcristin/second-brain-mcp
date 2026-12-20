"""Pure evidence parsing and deterministic source/project matching."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from typing import Any, Iterable

from .frontmatter import parse_frontmatter
from .memory_capture import SENSITIVE_RE


MAX_SOURCE_PASSAGES = 12
MAX_SOURCE_PASSAGE_CHARS = 2000
MAX_PROJECT_SUMMARY_CHARS = 600
MAX_NAMED_ENTITIES = 4096
MAX_ENTITY_WORDS = 8
_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_ENTITY_RE = re.compile(
    r"(?<![\w])[A-ZÀ-ÖØ-Þ][\w.-]*(?:\s+[A-ZÀ-ÖØ-Þ][\w.-]*){0,7}"
)
_WIKILINK_RE = re.compile(r"\[\[([^\]\r\n]+)\]\]")
_STOP_WORDS = frozenset(
    "a about after all also an and any are as at be been before between both but by "
    "can could did do does for from had has have he her here hers him his how i if in "
    "into is it its may me might more most my no not of on one or our ours out over "
    "same she should so some such than that the their theirs them then there these "
    "they this those through to too under up us very was we were what when where which "
    "who why will with would you your yours project source summary page memory notes "
    "related wiki index review status active canonical external"
    .split()
)


@dataclass(frozen=True)
class TextPassage:
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class SourceDocument:
    path: str
    requested_path: str
    summary_path: str
    title: str
    content: str
    document_text: str
    content_sha256: str
    document_sha256: str
    content_offset: int
    metadata: dict[str, str]


@dataclass(frozen=True)
class ProjectDocument:
    path: str
    title: str
    scope: str
    document_text: str
    document_sha256: str
    body_offset: int
    body: str
    metadata: dict[str, str]


def parse_raw_source(
    path: str,
    requested_path: str,
    raw: bytes,
    *,
    summary_path: str = "",
) -> SourceDocument | None:
    """Parse a retained raw source only when its stored body hash matches."""

    try:
        document = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    metadata = _parse_connection_frontmatter(document)
    frontmatter_end = _frontmatter_end(document)
    if metadata is None or frontmatter_end is None:
        return None
    title = metadata.get("title", "").strip()
    if not title or metadata.get("type") != "raw-source":
        return None
    prefix = f"# {title}\n\n"
    if not document.startswith(prefix, frontmatter_end):
        return None
    content_offset = frontmatter_end + len(prefix)
    projected_content = document[content_offset:]
    if not projected_content.endswith("\n"):
        return None
    stored_hash = metadata.get("content_hash", "")
    for content in (projected_content[:-1], projected_content):
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if stored_hash in {digest, f"sha256:{digest}"}:
            break
    else:
        return None
    return SourceDocument(
        path=path,
        requested_path=requested_path,
        summary_path=summary_path,
        title=title,
        content=content,
        document_text=document,
        content_sha256=digest,
        document_sha256=hashlib.sha256(raw).hexdigest(),
        content_offset=content_offset,
        metadata=metadata,
    )


def parse_project_document(path: str, raw: bytes) -> ProjectDocument | None:
    try:
        document = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    metadata = _parse_connection_frontmatter(document)
    body_offset = _frontmatter_end(document)
    if metadata is None or body_offset is None:
        return None
    title = metadata.get("title", "").strip()
    if not title:
        return None
    return ProjectDocument(
        path=path,
        title=title,
        scope=metadata.get("scope", "").strip(),
        document_text=document,
        document_sha256=hashlib.sha256(raw).hexdigest(),
        body_offset=body_offset,
        body=document[body_offset:],
        metadata=metadata,
    )


def _frontmatter_end(text: str) -> int | None:
    opening = re.match(r"---\r?\n", text)
    if opening is None:
        return None
    closing = re.search(r"\r?\n---\r?\n", text[opening.end() :])
    if closing is None:
        return None
    end = opening.end() + closing.end()
    # Retained raw projections and canonical wiki pages separate frontmatter
    # from the document body with a blank line. Keep that separator out of the
    # parsed body while preserving every subsequent physical character.
    if text.startswith("\r\n", end):
        end += 2
    elif text.startswith("\n", end):
        end += 1
    return end


def _parse_connection_frontmatter(text: str) -> dict[str, str] | None:
    """Parse either LF or CRLF headers without normalizing citation text."""

    return parse_frontmatter(text.replace("\r\n", "\n"))


def _wikilink_display_text(text: str) -> str:
    def display(match: re.Match[str]) -> str:
        target, separator, alias = match.group(1).partition("|")
        if separator:
            return alias
        if "/" in target or target.casefold().endswith(".md"):
            return ""
        return target

    return _WIKILINK_RE.sub(display, text)


def has_exact_project_wikilink(text: str, path: str, title: str) -> bool:
    """Require a path-qualified wiki link with the project's exact title."""

    return (path, title) in project_wikilink_references(text)


def project_wikilink_references(text: str) -> frozenset[tuple[str, str]]:
    """Return only explicit path-and-title references; never resolve/fetch them."""

    references = set()
    for match in _WIKILINK_RE.finditer(text):
        target, separator, alias = match.group(1).partition("|")
        if separator and target.strip() and alias.strip():
            references.add((target.strip(), alias.strip()))
            if len(references) >= MAX_NAMED_ENTITIES:
                break
    return frozenset(references)


def meaningful_terms(text: str) -> frozenset[str]:
    terms: set[str] = set()
    for match in _WORD_RE.finditer(_wikilink_display_text(text)):
        word = match.group()
        normalized = word.casefold()
        if len(word) >= 3 and not word.isdigit() and normalized not in _STOP_WORDS:
            terms.add(normalized)
    return frozenset(terms)


def named_entities(text: str) -> frozenset[str]:
    """Return exact case-folded proper-name tokens and contiguous phrases."""

    entities: set[str] = set()
    for match in _ENTITY_RE.finditer(_wikilink_display_text(text)):
        words = []
        for part in match.group().split():
            word = part.strip(".-")
            if word and word.casefold() not in _STOP_WORDS:
                words.append(word)
        if not words:
            continue
        words = words[:MAX_ENTITY_WORDS]
        for start in range(len(words)):
            for end in range(start + 1, len(words) + 1):
                phrase = " ".join(words[start:end]).casefold()
                if len(phrase) >= 3:
                    entities.add(phrase)
                    if len(entities) >= MAX_NAMED_ENTITIES:
                        return frozenset(entities)
    return frozenset(entities)


def split_passages(text: str, max_chars: int) -> list[TextPassage]:
    """Make deterministic non-overlapping spans no longer than max_chars."""

    passages: list[TextPassage] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + max_chars)
        if end < len(text):
            boundary = text.rfind("\n", start, end)
            if boundary > start + max_chars // 2:
                end = boundary + 1
        passages.append(TextPassage(start, end, text[start:end]))
        start = end
    return passages


def select_source_passages(
    content: str,
    project_summaries: Iterable[str],
    *,
    project_identities: Iterable[tuple[str, str]] = (),
) -> tuple[list[TextPassage], int, bool]:
    all_passages = split_passages(content, MAX_SOURCE_PASSAGE_CHARS)
    if len(all_passages) <= MAX_SOURCE_PASSAGES:
        return all_passages, len(content), True
    summaries = list(project_summaries)
    identities = list(project_identities)
    ranked: list[tuple[int, int, TextPassage]] = []
    for index, passage in enumerate(all_passages):
        score = max(
            (
                _match_score(
                    passage.text,
                    summary,
                    *(identities[summary_index] if summary_index < len(identities) else ("", "")),
                )
                for summary_index, summary in enumerate(summaries)
            ),
            default=0,
        )
        ranked.append((score, index, passage))
    selected = sorted(
        (row for row in ranked if row[0] > 0),
        key=lambda row: (-row[0], row[1]),
    )[:MAX_SOURCE_PASSAGES]
    if len(selected) < MAX_SOURCE_PASSAGES:
        chosen = {row[1] for row in selected}
        selected.extend(
            row for row in ranked if row[1] not in chosen
        )
        selected = selected[:MAX_SOURCE_PASSAGES]
    passages = [row[2] for row in sorted(selected, key=lambda row: row[1])]
    analyzed = sum(len(passage.text) for passage in passages)
    return passages, analyzed, analyzed == len(content)


def select_project_excerpt(
    project: ProjectDocument,
    source_terms: frozenset[str],
    source_entities: frozenset[str],
) -> TextPassage:
    spans: list[TextPassage] = []
    for key in ("title", "scope"):
        value = project.metadata.get(key, "")
        if not value:
            continue
        line_prefix = f"{key}:"
        match = re.search(rf"(?m)^{re.escape(line_prefix)}[^\r\n]*", project.document_text[:project.body_offset])
        if match:
            start, end = match.span()
            if end - start > MAX_PROJECT_SUMMARY_CHARS:
                spans.extend(_bounded_spans(project.document_text, start, end, MAX_PROJECT_SUMMARY_CHARS))
            else:
                spans.append(TextPassage(start, end, match.group()))
    spans.extend(
        TextPassage(
            project.body_offset + part.start,
            project.body_offset + part.end,
            part.text,
        )
        for part in split_passages(project.body, MAX_PROJECT_SUMMARY_CHARS)
    )
    if not spans:
        return TextPassage(project.body_offset, project.body_offset, "")
    return max(
        spans,
        key=lambda span: (
            len(meaningful_terms(span.text) & source_terms),
            len(named_entities(span.text) & source_entities),
            -span.start,
        ),
    )


def match_details(
    source_text: str,
    project_text: str,
    *,
    project_path: str = "",
    project_title: str = "",
) -> tuple[list[str], list[str]]:
    terms = sorted(meaningful_terms(source_text) & meaningful_terms(project_text))
    entities = (
        [project_title.casefold()]
        if project_path
        and project_title
        and has_exact_project_wikilink(source_text, project_path, project_title)
        else []
    )
    if len(terms) < 2 and not entities:
        return [], []
    return terms, entities


def match_score(
    source_text: str,
    project_text: str,
    project_path: str = "",
    project_title: str = "",
) -> int:
    terms, entities = match_details(
        source_text,
        project_text,
        project_path=project_path,
        project_title=project_title,
    )
    if not terms and not entities:
        return 0
    return len(terms) + len(entities) * 4


def make_citation(
    *,
    path: str,
    document_text: str,
    document_sha256: str,
    start: int,
    end: int,
    content_sha256: str = "",
) -> dict[str, Any]:
    excerpt = document_text[start:end]
    citation: dict[str, Any] = {
        "path": path,
        "document_sha256": document_sha256,
        "line_start": document_text.count("\n", 0, start) + 1,
        "line_end": document_text.count("\n", 0, max(start, end - 1)) + 1,
        "char_start": start,
        "char_end": end,
        "text": excerpt,
        "excerpt_sha256": hashlib.sha256(excerpt.encode("utf-8")).hexdigest(),
    }
    if content_sha256:
        citation["content_sha256"] = content_sha256
    return citation


def connection_reason(
    terms: list[str],
    entities: list[str],
    source_text: str,
    project_text: str,
) -> str:
    for item in entities[:1]:
        source_spelling = _evidence_spelling(source_text, item)
        project_spelling = _evidence_spelling(project_text, item)
        if source_spelling and project_spelling:
            return (
                "The cited passages share the exact named evidence "
                f"source “{source_spelling}” / project “{project_spelling}”."
            )
    quoted = []
    for term in terms[:3]:
        source_spelling = _evidence_spelling(source_text, term)
        project_spelling = _evidence_spelling(project_text, term)
        if source_spelling and project_spelling:
            quoted.append(f"source “{source_spelling}” / project “{project_spelling}”")
    return "The cited passages share the exact evidence " + "; ".join(quoted) + "."


def _match_score(
    left: str, right: str, project_path: str = "", project_title: str = ""
) -> int:
    return match_score(left, right, project_path, project_title)


def _bounded_spans(text: str, start: int, end: int, max_chars: int) -> list[TextPassage]:
    return [
        TextPassage(offset, min(offset + max_chars, end), text[offset : min(offset + max_chars, end)])
        for offset in range(start, end, max_chars)
    ]


def _evidence_spelling(text: str, normalized: str) -> str:
    if " " not in normalized:
        return next(
            (
                match.group()
                for match in _WORD_RE.finditer(text)
                if match.group().casefold() == normalized
            ),
            "",
        )
    words = normalized.split()
    if not words:
        return ""
    pattern = r"(?<![\w])" + r"\s+".join(re.escape(word) for word in words) + r"(?![\w])"
    match = re.search(pattern, text, re.IGNORECASE)
    return match.group() if match else ""
