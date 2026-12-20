"""Local topic selection for a technical lookup, before any provider screening.

Only exclude a weak lexical hit if local relevance and full-text checks agree.
No ranking feature uses the privacy label or the outcome of a provider call.
"""

from dataclasses import dataclass
import math
import os
import re

from . import local_reranker
from . import luna_reader as luna
from . import read_verification as rv
from .frontmatter import parse_frontmatter, strip_frontmatter
from .memory_paths import infer_page_type
from .project_catalog import sha256
from .read_verification_views import candidates
from .retrieval import search_terms
from .triage_evidence import safe_evidence_path, sensitive_text
from .trust_policy import trust_zone_for_path


_REVISION = re.compile(r"(?=.*\d)(?=.*[a-f])[a-f0-9]{7,40}")
_CORRECTION = re.compile(
    r"\b(?:correction|corrected|erratum|amendment|incorrect|mistake|override|"
    r"contradict\w*|retract\w*|исправл\w*|ошиб\w*|опроверж\w*|противореч\w*)\b"
)
_LINK = re.compile(r"\[\[([^\]|#]+)")
_SEPARATOR = re.compile(r"[\s_.-]+")


def enabled():
    return os.environ.get("SECOND_BRAIN_ANSWER_SELECTION") == "1" and bool(
        local_reranker.directory()
    )


def _identifiers(query):
    # A capitalized first word or a number on its own is not an identifier.
    words = re.findall(r"\b\w{3,}\b", query)
    return {
        word.casefold()
        for word in words
        if "_" in word
        or re.search(r"[a-z][A-Z]", word)
        or word.isupper() and word.isascii()
        or _REVISION.fullmatch(word.casefold())
    }


@dataclass(frozen=True)
class Selection:
    generation: int
    hashes: dict[str, str]
    items: list


def _local_record(root, path, *, allow_sensitive_echo=False):
    absolute = safe_evidence_path(root, path)
    with absolute.open("rb") as file:
        raw = file.read(luna.document_limit() + 1)
    if len(raw) > luna.document_limit():
        return None
    text = raw.decode("utf-8")
    metadata = parse_frontmatter(text) or {}
    body = strip_frontmatter(text)
    # Only the offline reader may keep a sensitive record repeating its own
    # label as a veto. Never admit nested private / protected classifications.
    restricted = luna.RESTRICTED_LINE.search(body)
    if restricted and allow_sensitive_echo and metadata.get("privacy") == "sensitive":
        restricted = luna.RESTRICTED_LINE.search(
            re.sub(r"(?im)^[ \t]*privacy:[ \t]*sensitive[ \t]*$", "", body)
        )
    if (
        trust_zone_for_path(path, metadata) not in ("canonical", "reviewed")
        or infer_page_type(path) == "person"
        or metadata.get("type", "").casefold() in ("person", "goal")
        or metadata.get("privacy", "").casefold() not in ("", "public", "personal", "sensitive")
        or metadata.get("retracted_at")
        or sensitive_text(text)
        or luna.SECRET.search(text)
        or restricted
    ):
        return None
    return sha256(raw), metadata, body


def _hits(keys, text):
    # Compare full and abbreviated SHA prefixes in both directions. Look through
    # the entire local record, even when the CPU model saw just the beginning.
    normalized = _SEPARATOR.sub("_", text)
    hits = {key for key in keys if key in text or key in normalized}
    revisions = [key for key in keys - hits if _REVISION.fullmatch(key)]
    if revisions:
        for word in re.findall(r"(?<![0-9a-f])[0-9a-f]{7,40}(?![0-9a-f])", text):
            hits.update(key for key in revisions if key.startswith(word))
    return hits


def _linked(text, path):
    if path in text:
        return True
    name = path.rsplit("/", 1)[-1].removesuffix(".md")
    return any(
        target.strip().removesuffix(".md").rsplit("/", 1)[-1] == name
        for target in _LINK.findall(text)
    )


def _keep(query, keys, records, scores):
    paths = list(records)
    best = max(paths, key=scores.get)
    if scores[best] < 0.90:
        return set(paths)
    terms = {term for term in search_terms(query) if len(term) > 2}
    overlap = {}
    keep = {paths[0], best}
    for path, (_, meta, body) in records.items():
        title = meta.get("title", "")
        text = f"{path}\n{title}\n{body}".casefold()
        all_fields = text + "\n" + "\n".join(meta.values()).casefold()
        matched = _hits(keys, all_fields)
        overlap[path] = terms.intersection(re.findall(r"\w+", text)) | matched
        if best == path and (not matched or len(overlap[path]) < 3):
            return set(paths)
        if (
            matched
            or scores[path] >= 0.02
            or meta.get("supersedes")
            or meta.get("superseded_by")
            or _CORRECTION.search(text)
        ):
            keep.add(path)
        for other in paths:
            if other != path and _linked(all_fields, other.casefold()):
                keep.update((path, other))
    for path in paths:
        if len(overlap[path] & overlap[best]) >= 0.65 * len(overlap[best]):
            keep.add(path)
    return keep


def select(context, query, recall):
    """Pin all original hits, including those ranked out of the answer set."""
    if not enabled() or not luna.screened(query) or recall.get("conflicts") or recall.get("degraded"):
        return None
    keys = _identifiers(query)
    items = candidates(recall)[:rv.MAX_SOURCES]
    if not keys or len(items) < 4:
        return None
    paths = [item["path"] for item in items]
    rv.validate_inputs(query, paths, [], "")
    records = {}
    try:
        with context.read_snapshot() as generation:
            for path in paths:
                value = _local_record(context.root, path)
                if not value:
                    return None
                records[path] = value
    except (OSError, ValueError):
        return None
    # No inference under the wiki lock. The caller revalidates all these hashes
    # before a provider request and before publishing an answer.
    inputs = [
        dict(path=path, title=meta.get("title", "")[:200], snippet=body.strip()[:1200])
        for path, (_, meta, body) in records.items()
    ]
    result = local_reranker.score(query, inputs, timeout_seconds=1.2)
    if (
        result.status != "succeeded"
        or set(result.scores) != set(paths)
        or not all(math.isfinite(x) and 0 <= x <= 1 for x in result.scores.values())
    ):
        return None
    keep = _keep(query, keys, records, result.scores)
    if len(keep) == len(items):
        return None
    return Selection(
        generation,
        {path: data[0] for path, data in records.items()},
        [item for item in items if item["path"] in keep],
    )
