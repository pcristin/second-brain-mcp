"""Route factual answers. Pin the same screened sources for drafting, checking and fallback."""

import os
import time
from dataclasses import asdict, dataclass

from . import luna_reader as luna
from . import answer_selection
from . import read_verification as rv
from .memory_paths import infer_page_type
from .metrics import record_metric
from .project_catalog import canonical_json, sha256
from .read_verification_views import candidates, verified_answer
from .taxonomy_filters import TaxonomyFilter
from .trust_policy import trust_zone_for_path


def provider():
    route = os.environ.get("SECOND_BRAIN_ANSWER_PROVIDER", "jev").strip().lower()
    return route if route in ("shadow", "luna") else "jev"


@dataclass(frozen=True)
class Evidence:
    generation: int
    documents: list
    items: list
    protected_goal: bool = False
    selection: answer_selection.Selection | None = None

    @property
    def long_note(self):
        return any(d.get("long_note") for d in self.documents)

    @property
    def identity(self):
        return self.generation, {d["path"]: d["sha256"] for d in self.documents}

    def validate(self, context):
        checks = self.documents
        if self.selection:
            checks = [
                {"path": path, "sha256": digest}
                for path, digest in self.selection.hashes.items()
            ]
        if not rv.unchanged(context.verification, self.generation, checks):
            raise luna.Withhold("source_changed")


def prepare(
    context, query, recall, *, pinned=None, page_types=None, as_of="", selection=None, **filters
):
    items = candidates(recall)[: rv.MAX_SOURCES]
    if not items or not query:
        raise luna.Withhold("no_candidates")
    if not luna.screened(query):
        raise luna.Withhold("sensitive_request")
    paths = [item["path"] for item in items]
    rv.validate_inputs(query, paths, [], as_of)
    generation, docs, warnings = rv.snapshot(
        context.verification, paths, document_limit=luna.document_limit()
    )
    if selection and (
        generation != selection.generation
        or any(selection.hashes.get(d["path"]) != d["sha256"] for d in docs)
    ):
        raise luna.Withhold("source_changed")
    if warnings or len(docs) != len(paths):
        raise luna.Withhold(warnings[0] if warnings else "source_unavailable")
    selected = TaxonomyFilter.parse(**filters)
    protected_goal = False
    for doc in docs:
        path, metadata = doc["path"], doc["metadata"]
        if pinned and (
            pinned.generation != generation or pinned.hashes.get(path) != doc["sha256"]
        ):
            raise luna.Withhold("source_changed")
        zone = trust_zone_for_path(path, metadata)
        folder_type = infer_page_type(path)
        kind = (metadata.get("type") or folder_type).casefold()
        privacy = str(metadata.get("privacy", "")).casefold()
        goal = zone == "protected" and kind == "goal"
        # Implicit goal protection is a write safeguard. Never infer outbound
        # permission from the goal type when the owner explicitly protected it.
        if (
            kind == "person"
            or folder_type == "person"
            or privacy not in ("", "public", "personal")
            or luna.RESTRICTED_LINE.search(doc["text"])
        ):
            raise luna.Withhold("source_excluded")
        if goal and (
            metadata.get("trust_zone")
            or privacy != "personal"
            or metadata.get("source_ref")
            or metadata.get("source_uri")
        ):
            raise luna.Withhold("source_excluded")
        protected_goal |= goal
        if (
            metadata.get("retracted_at")
            or not selected.matches(metadata)
            or page_types
            and kind not in page_types
            or (not goal and zone not in ("canonical", "reviewed"))
            or not luna.screened(canonical_json(doc))
        ):
            raise luna.Withhold("source_excluded")
    return Evidence(generation, docs, items, protected_goal, selection)


def response(
    query, recall, *, evidence=None, warning="", claim="", citations=None, digest=""
):
    citations = citations or []
    unavailable = warning == "luna_unavailable"
    answered = bool(claim)
    status = (
        "answered"
        if answered
        else "verification_unavailable"
        if unavailable
        else "missing_context"
    )
    message = (
        "Answer verification is unavailable."
        if unavailable
        else "I could not verify a complete answer from the available records."
    )
    docs = evidence.documents if evidence else []
    paths = [d["path"] for d in docs]
    verified = {
        "model": luna.MODEL,
        "policy_version": luna.POLICY,
        "status": "verified"
        if answered
        else "unavailable"
        if unavailable
        else "partial",
        "request_sha256": digest,
        "cache_hit": False,
        "warnings": [warning] if warning else [],
        "coverage": {
            "requested_sources": min(len(candidates(recall)), rv.MAX_SOURCES),
            "examined_sources": len(docs),
            "complete": bool(docs),
        },
        "sources": [{"path": d["path"], "content_sha256": d["sha256"]} for d in docs],
        "claims": [
            {
                "text": claim,
                "citation_paths": [c["path"] for c in citations],
                "judgment": "supported",
                "usable": True,
            }
        ]
        if answered
        else [],
    }
    return {
        "mode": recall["mode"],
        "query": query,
        "status": status,
        "missing_context": status == "missing_context",
        "answer": claim if answered else message,
        "citations": citations,
        "top_candidate_paths": paths,
        "missing_signals": [
            *recall.get("missing_signals", []),
            *([warning] if warning else []),
        ],
        "verification": verified,
    }


def luna_answer(context, query, recall, limit, evidence, usage, as_of=""):
    deadline = time.monotonic() + luna.BUDGET
    docs = evidence.documents
    data = {"question": query, "records": luna.records(docs)}
    if as_of:
        data["requested_as_of"] = as_of
    evidence.validate(context)
    draft = luna.request(context, luna.draft_input(data, usage), deadline, usage)
    evidence.validate(context)
    claim, quotes = luna.evidence(draft, docs, limit)
    digest = check_answer(
        context, query, evidence, claim, list(quotes), as_of, deadline, usage
    )
    citations = []
    for i, quote in quotes.items():
        doc = docs[i - 1]
        item = evidence.items[i - 1]
        citations.append(
            {
                "path": doc["path"],
                "title": doc["metadata"].get("title", item.get("title", "")),
                "rank": i,
                "snippet": quote,
                "evidence": quote,
                "content_sha256": doc["sha256"],
                "rank_signals": item.get("rank_signals", []),
                "score": item.get("score", 0.0),
            }
        )
    return response(
        query,
        recall,
        evidence=evidence,
        claim=claim,
        citations=citations,
        digest=digest,
    )


def check_answer(context, query, evidence, claim, cited, as_of, deadline, usage):
    """Verify the exact proposed sentence against every original, never the draft windows."""
    check = {
        "question": query,
        "records": luna.records(evidence.documents),
        "cited": cited,
        "answer": claim,
    }
    if as_of:
        check["requested_as_of"] = as_of
    evidence.validate(context)
    outcome = luna.request(context, check, deadline, usage, check=True)
    evidence.validate(context)
    if outcome.get("agreement") == "conflict":
        raise luna.Withhold("conflict")
    if outcome != luna.ACCEPT:
        raise luna.Withhold("answer_rejected")
    return sha256(
        canonical_json([luna.MODEL, luna.POLICY, check, evidence.identity[1]]).encode()
    )


def jev_answer(context, query, recall, limit, evidence, **kwargs):
    """Do not return a Jev excerpt that only answered part of a question."""
    if not rv.enabled(context.verification):
        return response(query, recall, warning="luna_unavailable")
    evidence.validate(context)
    result = verified_answer(
        context, query, recall, limit, fixed_evidence=evidence.identity, **kwargs
    )
    evidence.validate(context)
    verification = result["verification"]
    if result["status"] == "answered":
        sources = {d["path"]: d for d in evidence.documents}
        citations = result["citations"]
        for cite in citations:
            source = sources[cite["path"]]
            quote = cite["evidence"]
            if quote.startswith("Historical record") and ": " in quote:
                quote = quote.split(": ", 1)[1]
            span = luna.literal_span(source["text"], quote)
            cite.update(evidence=span, snippet=span, content_sha256=source["sha256"])
        if len(result["answer"]) > 1200:
            raise luna.Withhold("invalid_draft")
        claim = {
            "text": result["answer"],
            "citation_paths": [c["path"] for c in citations],
        }
        final = rv.verify(
            context.verification,
            query=query,
            claims=[claim],
            evidence_paths=list(sources),
            as_of=kwargs.get("as_of", ""),
            expected_evidence=evidence.identity,
            answer_only=True,
            complete_answer=True,
        )
        evidence.validate(context)
        verification = {
            **final,
            "attempts": [
                *verification["attempts"],
                {"status": final["status"], "request_sha256": final["request_sha256"]},
            ],
        }
        if not (
            final["coverage"]["complete"]
            and final["claims"]
            and final["claims"][0]["usable"]
        ):
            unavailable = final["status"] in (
                "pending",
                "unavailable",
                "disabled",
                "unchecked",
            )
            result.update(
                status="verification_unavailable" if unavailable else "missing_context",
                missing_context=not unavailable,
                answer="I could not verify a complete answer.",
                citations=[],
                missing_signals=[*result["missing_signals"], "no_verified_support"],
            )
    result["verification"] = (
        verification
        if evidence.protected_goal
        else {
            **verification,
            "warnings": [*verification["warnings"], "luna_unavailable"],
        }
    )
    return result


def local_review(query, *, page_types=None, as_of="", pinned=None, **filters):
    """Give the caller a local lookup, never fragments of excluded evidence."""
    args = {
        "query": query,
        "mode": "fast",
        "compact": True,
        "include_recent": False,
        "limit": 5,
    }
    if page_types:
        args["page_types"] = page_types
    if as_of:
        args["as_of"] = as_of
    args.update({k: v for k, v in filters.items() if v is not None})
    return {"tool": "recall_context", "arguments": args}


def routed_answer(context, route, query, recall, limit, **kwargs):
    """Shadow returns the incumbent answer and never publishes the candidate."""
    shadow = route == "shadow"
    incumbent = None
    started = time.monotonic()
    usage = luna.Usage()
    reason = ""
    fallback_used = False
    evidence = None
    selection = None
    original = recall
    try:
        if not shadow and not any(kwargs.get(k) for k in ("pinned", "page_types", "as_of")):
            selection = answer_selection.select(context.verification, query, recall)
            if selection:
                recall = dict(recall, recommended_context=selection.items, related_context=[])
        evidence = prepare(context, query, recall, selection=selection, **kwargs)
        if shadow and not evidence.long_note and rv.enabled(context.verification):
            incumbent = verified_answer(
                context,
                query,
                recall,
                limit,
                fixed_evidence=evidence.identity,
                **kwargs,
            )
        if evidence.protected_goal and not luna.personal_goals():
            if evidence.long_note:
                raise luna.Withhold("source_too_large")
            reason = "protected_goal"
            candidate = response(query, recall, warning=reason)
            if not shadow:
                incumbent = jev_answer(
                    context, query, recall, limit, evidence, **kwargs
                )
        else:
            try:
                candidate = luna_answer(
                    context,
                    query,
                    recall,
                    limit,
                    evidence,
                    usage,
                    kwargs.get("as_of", ""),
                )
            except luna.Unavailable:
                reason = "luna_unavailable"
                candidate = response(query, recall, warning=reason)
                if not shadow and not evidence.long_note:
                    fallback_used = rv.enabled(context.verification)
                    incumbent = jev_answer(
                        context, query, recall, limit, evidence, **kwargs
                    )
    except luna.Withhold as exc:
        reason = str(exc)
        candidate = response(query, recall, warning=reason)
        if evidence and reason in (
            "unknown",
            "conflict",
            "answer_rejected",
            "invalid_quote",
            "invalid_draft",
        ):
            try:
                evidence.validate(context)
                candidate["top_candidate_paths"] = [
                    d["path"] for d in evidence.documents
                ]
            except luna.Withhold:
                reason = "source_changed"
                candidate = response(query, recall, warning=reason)
    if shadow and incumbent:
        if incumbent["status"] == "answered":
            paths = [s["path"] for s in incumbent["verification"]["sources"]]
            expected = {
                s["path"]: s.get("content_sha256")
                for s in incumbent["verification"]["sources"]
            }
            _, latest, warnings = rv.snapshot(context.verification, paths)
            if warnings or {s["path"]: s["sha256"] for s in latest} != expected:
                incumbent = response(query, recall, warning="source_changed")
        result = incumbent
    elif shadow:
        result = response(query, recall, warning=reason or "luna_unavailable")
    else:
        result = incumbent or candidate
    if (not shadow and reason == "source_excluded" and evidence is None
            and not any(kwargs.get(k) for k in ("pinned", "page_types", "as_of", "category", "tags"))):
        from . import local_answers
        try:
            result = local_answers.answer(context, query, original, selection) or result
        except (OSError, ValueError, TimeoutError):
            # An unreadable local snapshot cannot authorize any provider call.
            pass
    if result["status"] not in ("answered", "local_answer") and reason in (
        "source_too_large",
        "request_too_large",
        "source_excluded",
        "invalid_quote",
        "protected_goal",
        "luna_unavailable",
        "source_unavailable",
    ):
        result["local_review"] = local_review(query, **kwargs)
        result["missing_signals"].append("local_review_required")
        result["answer"] = (
            "I could not verify this answer with the full evidence. "
            "Use local_review for a local lookup and inspect the original records."
        )
    if selection and result["status"] == "answered":
        result["local_selection"] = {
            "considered": len(selection.hashes),
            "retained": len(selection.items),
        }
    record_metric(
        context.verification.root,
        "answer_provider",
        route=route,
        status=result["status"],
        luna_status=candidate["status"],
        reason=reason or "accepted",
        jev_status=incumbent["status"] if incumbent else "unused",
        fallback=fallback_used,
        long_note=bool(evidence and evidence.long_note),
        personal_goal=bool(evidence and evidence.protected_goal),
        local_review="local_review" in result,
        selection_removed=len(selection.hashes) - len(selection.items) if selection else 0,
        duration_ms=round((time.monotonic() - started) * 1000),
        **asdict(usage),
    )
    return result
