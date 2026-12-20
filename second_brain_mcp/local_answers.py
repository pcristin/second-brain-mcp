"""A local quotation for a single fact when the outbound evidence set is excluded.

Restricted hits can veto an answer. They never supply a response field.
"""

from datetime import datetime, timezone
import math
import re

from . import answer_selection as selection
from . import local_fields, local_reader, local_reranker, luna_reader
from . import read_verification as rv
from .answer_context import is_answer_control_instruction_sentence, is_answer_qualifier_sentence
from .project_catalog import canonical_json, sha256
from .read_verification_views import candidates
from .retrieval import search_terms

POLICY = "local-extract-v2"
_QUESTION = re.compile(r"\b(?:which|where|when|what|how (?:long|many|much)|како\w*|сколько|где|когда)\b", re.I)
_DISPUTE = re.compile(
    r"(?:^|[.!?]\s+)(?:correction|erratum|amendment|actually|исправление)\b|"
    r"\b(?:contradicts?|противоречит|отменено)\b", re.I | re.M
)
_UNCERTAIN = re.compile(
    r"\b(?:superseded|retracted|incorrect|proposed|unless|possibly|planned|"
    r"would|could|might|should|not|never|only if|only when|provided that|except)\b", re.I
)
_COUNT = re.compile(r"\b(?:\d+|zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b", re.I)
_DURATION = re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|s|seconds?|milliseconds?|minutes?|hours?)\b", re.I)
_PORT = re.compile(r"(?:localhost|(?:\d{1,3}\.){3}\d{1,3}|\[::1\]):(\d{1,5})\b", re.I)
_FILE = re.compile(r"(?<![\w.-])[\w-]+(?:\.[\w-]+)*\.[a-zA-Z][a-zA-Z0-9]{0,10}\b")
_REVISION = re.compile(r"\b(?=[a-f0-9]*\d)(?=[a-f0-9]*[a-f])[a-f0-9]{7,40}\b", re.I)


def enabled():
    return bool(local_reader.directory() and local_reranker.directory())


def _eligible(query, recall, field=None):
    # A relative time clause can narrow a single question. Coordinated
    # requests and requests for current truth require a full reader.
    interrogatives = [w.lower() for w in _QUESTION.findall(query)]
    return (
        len(query) <= 400 and query.count("?") <= 1 and "\n" not in query
        and bool(interrogatives) and interrogatives[1:] in ([], ["when"])
        and not re.search(r"\b(?:or|или|и|current(?:ly)?|latest|today|сейчас|сегодня)\b", query, re.I)
        and (not re.search(r"\band\b", query, re.I)
             or field is not None and field.kind == "location"
             or interrogatives == ["how many"] and re.search(r"\band \w+\??$", query, re.I))
        and not is_answer_control_instruction_sentence(query)
        and luna_reader.screened(query)
        and not recall.get("degraded") and not recall.get("conflicts")
    )


def _focus(terms, body):
    """Score an 800-character topical window with both neighbors."""
    if len(body) <= 900:
        return body
    lower = body.lower()
    start = max(range(0, len(body) - 200, 320),
                key=lambda i: sum(t in lower[i:i + 800] for t in terms))
    return body[max(0, start - 100):start + 910]


def _subject(query, scores, records, revisions, field):
    if set(scores) != set(records) or not all(math.isfinite(v) and 0 <= v <= 1 for v in scores.values()):
        return None
    path = max(scores, key=scores.get)
    _, meta, body = records[path]
    if (
        meta.get("privacy", "").casefold() not in {"public", "personal"}
        or meta.get("status", "").casefold() not in {"active", "done", ""}
        or any(meta.get(k) for k in ("valid_until", "superseded_by", "supersedes"))
        or not luna_reader.screened(canonical_json([path, meta, body]))
        or is_answer_control_instruction_sentence(body)
        or _DISPUTE.search(body)
    ):
        return None
    if meta.get("valid_from"):
        start = datetime.fromisoformat(meta["valid_from"].replace("Z", "+00:00"))
        if not start.tzinfo:
            start = start.replace(tzinfo=timezone.utc)
        if start > datetime.now(timezone.utc):
            return None
    if revisions and not all(re.search(r"(?<![a-f0-9])" + rev, body, re.I) for rev in revisions):
        return None
    if scores[path] < 0.9 and not (revisions and scores[path] >= 0.4):
        return None
    terms = {t for t in search_terms(query) if len(t) > 2}
    common = terms.intersection(re.findall(r"\w+", body.lower()))
    if field and field.kind == "limit" and re.search(r"\bcharacters\b", body, re.I):
        common.add("character")
    if not revisions and len(common) < 3:
        return None
    rivals = []
    for other, (_, _, text) in records.items():
        if path == other:
            continue
        lower = text.lower()
        if (_DISPUTE.search(text) or selection._linked(lower, path.lower())
                or selection._linked(body.lower(), other.lower())):
            return None
        # A competing record can be relevant even if the ranker missed a
        # late mention, an expanded commit ID or a shortened subject.
        same_revision = bool(revisions and selection._hits(set(revisions), lower))
        matches = common.intersection(re.findall(r"\w+", lower))
        overlap = len(matches) >= 3 and matches == common.difference(revisions) and (
            not revisions or any(r in common for r in revisions))
        if field:
            close = overlap or scores[other] >= 0.9
            if luna_reader.RESTRICTED_LINE.search(text) and (same_revision or close):
                return None
            rivals.append(local_fields.Rival(text, close, same_revision))
        elif same_revision or overlap:
            return None
    return path, rivals


def _value(query, body, prediction):
    """Constrain spans to the requested field. Refuse ambiguous repairs."""
    if not prediction:
        return None
    answer, margin = prediction
    if not answer or answer not in body or len(answer) > 160 or not math.isfinite(margin):
        return None
    sentence = _sentence(body, answer)
    if not sentence:
        return None
    if margin < 1 and not _explicit_duration(query, body, sentence, answer):
        return None
    if re.search(r"\bwhere\b", query, re.I) and "/" not in answer:
        return None
    count = re.search(r"\bhow many (.+?) (?:did|were|are|does|do|have|has)\b", query, re.I)
    if count:
        if re.search(r"\b(?:did|does|for) each\b", query, re.I):
            return None
        if any(t not in body.lower() for t in search_terms(count[1]) if len(t) > 2):
            return None
    # Check the requested attribute independently of the project/release.
    field = re.search(r"\b(?:which|what) ([\w ._-]{1,50}?) (?:was|were|did|does|is|are)\b", query, re.I)
    port = field and re.search(r"\bport\b", field[1], re.I)
    if field and not port and not any(w in body.lower() for w in search_terms(field[1]) if len(w) > 2):
        return None
    if field and re.search(r"\b(?:field|parameter|argument)\b", field[1], re.I):
        if not re.fullmatch(r"[\w.-]+", answer) or not re.search(r"[_-]|[a-z][A-Z]", answer):
            return None
    if port:
        ports = set(_PORT.findall(body))
        if len(ports) != 1 or not _PORT.search(body[max(0, body.index(answer) - 180):body.index(answer) + 180]):
            return None
        answer = ports.pop()
        if not 0 < int(answer) <= 65535:
            return None
    if field and re.search(r"\bfile\b", field[1], re.I) and not _FILE.search(answer):
        # Match a filename in the same sentence as the predicted field.
        names = set(_FILE.findall(sentence))
        if len(names) != 1:
            return None
        answer = names.pop()
    if re.search(r"\b(?:how many|number|сколько)\b", query, re.I) and not _COUNT.search(answer):
        return None
    if re.search(r"\b(?:what|which|какой) (?:percent\w*|процент\w*)\b", query, re.I) and "%" not in answer:
        return None
    if re.search(r"\bversion\b", query, re.I) and not re.search(r"\d", answer):
        return None
    return answer


def _explicit_duration(query, body, sentence, answer):
    """Accept an exact label and a unique literal duration even if the model abstains."""
    if _DURATION.findall(body) != [answer] or not re.search(r"\b(?:time|duration)\b", query, re.I):
        return False
    label = re.search(r"\b(\w{3,} \w{3,}) (?:time|duration)\b", query, re.I)
    return bool(label and re.search(
        r"\b" + re.escape(label[1]) + r" (?:took|was|lasted) " + re.escape(answer) + r"\b",
        sentence, re.I,
    ))


def _sentence(body, value):
    # Never attach a repeated value to the wrong sentence or accept a
    # decimal/version fragment as the complete number.
    pattern = re.compile(r"(?<!\w)(?<!\d[.,])" + re.escape(value) + r"(?!\w|[.,]\d)")
    if len(pattern.findall(body)) != 1:
        return None
    sentences = re.split(r"(?<=[.!?])\s+|\n+", body)
    for i, text in enumerate(sentences):
        if pattern.search(text):
            neighbors = sentences[max(0, i - 1):i + 2]
            if any(is_answer_qualifier_sentence(s) for s in neighbors):
                return None
            return text.strip() if len(text) <= 600 else None
    return None


def _extract(query, records, revisions, field):
    prompt = field.prompt if field else query
    terms = search_terms(prompt)
    inputs = [
        dict(path=p, title=m.get("title", "")[:160], snippet=_focus(terms, b.strip()))
        for p, (_, m, b) in records.items()
    ]
    ranked = local_reranker.score(prompt, inputs, timeout_seconds=1.6)
    if ranked.status != "succeeded":
        return None
    subject = _subject(prompt, ranked.scores, records, revisions, field)
    if not subject:
        return None
    path, rivals = subject
    body = records[path][2].strip()
    prediction = local_reader.predict(prompt, body)
    if field:
        fact = local_fields.extract(field, query, body, prediction)
        if not fact:
            return None
        answer, quote = fact
    else:
        answer = _value(query, body, prediction)
        if not answer:
            return None
        quote = _sentence(body, answer)
    if not quote or quote.startswith("#") or not luna_reader.screened(quote) or _UNCERTAIN.search(quote):
        return None
    if field:
        if all(local_fields.compatible(field, quote, rival) for rival in rivals):
            return path, answer, quote
        return None
    for p, score in ranked.scores.items():
        if p != path and score >= 0.90:
            corroboration = _sentence(records[p][2], answer)
            if (not corroboration or _UNCERTAIN.search(corroboration)
                    or re.search(r"\b(?:supersedes|instead of|corrected)\b", records[p][2], re.I)):
                return None
    return path, answer, quote


def _result(query, recall, path, answer, quote, records):
    digest, meta, _ = records[path]
    source = {"path": path, "content_sha256": digest}
    return {
        "mode": recall["mode"], "query": query, "status": "local_answer",
        "missing_context": False, "answer": answer,
        "citations": [{**source, "title": meta.get("title", ""), "rank": 1,
                       "snippet": quote, "evidence": quote, "rank_signals": ["local_reader"]}],
        "top_candidate_paths": [path], "missing_signals": ["source_excluded"],
        "verification": {
            "status": "quote_matched", "policy_version": POLICY, "model": local_reader.MODEL,
            "cache_hit": False, "warnings": ["local_extract_only"],
            "request_sha256": sha256(canonical_json([POLICY, query, source, answer, quote]).encode()),
            "sources": [source], "claims": [],
            "coverage": {"requested_sources": len(records), "examined_sources": 1, "complete": False},
        },
    }


def answer(context, query, recall, pinned):
    if not enabled() or len(query) > 400:
        return None
    revisions = _REVISION.findall(query.lower())
    field = local_fields.identify(query, revisions)
    if not _eligible(query, recall, field):
        return None
    original = candidates(recall)[:rv.MAX_SOURCES]
    if not original or len(revisions) > 1:
        return None
    # This second ranking may use cached embeddings and derived signals.
    # Fast mode never sends the query or candidate text to a provider.
    supplement = revisions[0] if field and field.kind == "tests" else query
    limit = 20 if field and field.kind == "location" else 5
    more = context.recall_context(query=supplement, limit=limit, mode="fast",
                                  include_recent=False, refresh_index=False)
    if more.get("degraded") or more.get("conflicts"):
        return None
    paths = dict.fromkeys(x["path"] for x in [*original, *candidates(more)[:5]])
    verification = context.verification
    with verification.read_snapshot() as generation:
        records = {}
        for path in paths:
            record = selection._local_record(
                verification.root, path, allow_sensitive_echo=bool(field and revisions)
            )
            if not record:
                return None
            records[path] = record
    if pinned and (generation != pinned.generation or any(
            p not in records or records[p][0] != h for p, h in pinned.hashes.items())):
        return None
    picked = _extract(query, records, revisions, field)
    if not picked:
        return None
    checks = [{"path": p, "sha256": record[0]} for p, record in records.items()]
    if not rv.unchanged(verification, generation, checks):
        return None
    return _result(query, recall, *picked, records)
