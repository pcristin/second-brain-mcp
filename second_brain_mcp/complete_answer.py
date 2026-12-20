"""Evaluate one complete answer submitted by an agent. No automatic source expansion."""

import time
from dataclasses import asdict

from . import answer_routing as routing
from . import luna_reader as luna
from . import read_verification as rv
from .metrics import record_metric
from .read_verification_views import candidates


def verify_complete(context, query, paths, claims, as_of):
    rv.validate_inputs(query, paths, claims, as_of)
    if len(claims) != 1:
        raise ValueError("expected_one_final_answer")
    claim = claims[0]
    text = claim["text"]
    recall = {"mode": "fast", "recommended_context": [{"path": p} for p in paths]}

    def withheld(reason):
        return routing.response(query, recall, warning=reason)["verification"]

    if not luna.screened(text):
        return withheld("sensitive_request")
    if [x["path"] for x in candidates(recall)] != paths:
        return withheld("source_excluded")
    try:
        evidence = routing.prepare(context, query, recall, as_of=as_of)
    except luna.Withhold as exc:
        return withheld(str(exc))

    def verify_with_jev():
        if evidence.long_note:
            return withheld("source_too_large")
        return rv.verify(
            context.verification,
            query=query,
            evidence_paths=paths,
            claims=claims,
            as_of=as_of,
            expected_evidence=evidence.identity,
            answer_only=True,
            complete_answer=True,
        )

    if routing.provider() != "luna" or (
        evidence.protected_goal and not luna.personal_goals()
    ):
        return verify_with_jev()
    indexes = [paths.index(p) + 1 for p in claim["citation_paths"]]
    started = time.monotonic()
    usage = luna.Usage()
    decision = "accepted"
    try:
        digest = routing.check_answer(
            context, query, evidence, text, indexes, as_of, started + luna.BUDGET, usage
        )
        return routing.response(
            query,
            recall,
            evidence=evidence,
            claim=text,
            digest=digest,
            citations=[{"path": p} for p in claim["citation_paths"]],
        )["verification"]
    except luna.Unavailable:
        decision = "luna_unavailable"
        if not evidence.long_note and rv.enabled(context.verification):
            return verify_with_jev()
        return withheld(decision)
    except luna.Withhold as exc:
        decision = str(exc)
        return withheld(decision)
    finally:
        record_metric(
            context.verification.root,
            "complete_answer_check",
            reason=decision,
            duration_ms=round((time.monotonic() - started) * 1000),
            **asdict(usage),
        )
