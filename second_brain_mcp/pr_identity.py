"""Match a single explicit pull request before reranking and answer generation."""

import re

PR_TOPIC = re.compile(r"(?:pr\s*#?\s*|pull request\s*#?\s*|#)?([0-9]{1,12})", re.IGNORECASE)
PR_REF = re.compile(
    r"(?:(?<!\w)(?:pr\s*#?\s*|pull request\s*#?\s*)|/pull/)([0-9]{1,12})(?!\w)", re.IGNORECASE
)
NUMBER_REF = re.compile(r"(?<!\w)#([0-9]{1,12})(?!\w)")


def reference(text):
    # A bare # before an explicit PR often identifies the issue being fixed.
    if ref := PR_REF.search(text):
        return ref
    if re.search(r"\b(?:issue|ticket|тикет|задача)\s*#", text, re.IGNORECASE):
        return None
    return NUMBER_REF.search(text)


def primary_pr(text):
    ref = reference(text)
    return ref[1] if ref else ""


def single_pr(query):
    """Ignore ordinary issues, bare numbers and multi-PR comparisons."""
    ref = PR_REF.search(query)
    if not ref:
        return ""
    if any(m[1] != ref[1] for m in PR_REF.finditer(query)):
        return ""
    if any(m[1] != ref[1] for m in NUMBER_REF.finditer(query)):
        return ""
    return ref[1]


def _mentions(label, query):
    return re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", query, re.IGNORECASE)


def _project_before_pr(query):
    """A project-like word immediately before PR can rule out a different scope.

    It never broadens retrieval or assigns a scope to an unscoped document.
    """
    prefix = query[: PR_REF.search(query).start()].rstrip()
    token = re.search(r"[\w.-]+$", prefix)
    if not token or not token[0][0].isupper():
        return ""
    if token[0].casefold() in {
        "is",
        "was",
        "did",
        "does",
        "has",
        "check",
        "review",
        "show",
        "find",
        "when",
        "which",
        "what",
        "этот",
        "какой",
        "проверь",
        "статус",
        "по",
        "про",
        "как",
        "что",
        "когда",
        "покажи",
    }:
        return ""
    return token[0]


def _matches(doc, number):
    if ref := PR_REF.search(doc["title"]):
        return ref[1] == number
    # A general release log can still be direct evidence if it covers only that PR.
    body = doc.get("content", "")
    if PR_REF.search(body):
        return {m[1] for m in PR_REF.finditer(body)} == {number}
    return primary_pr(doc["title"]) == number


def restrict_selection(selection, paths):
    # Keep warning types and conservative conflict handling without presenting unrelated paths.
    def diagnostic(warning):
        parts = warning.split(":")
        if any(p.startswith("wiki/") and p not in paths for p in parts[1:]):
            return parts[0]
        return warning

    selection["warnings"] = list(dict.fromkeys(map(diagnostic, selection["warnings"])))
    conflicts = []
    for conflict in selection["conflicts"]:
        values = [{**v, "paths": [p for p in v["paths"] if p in paths]} for v in conflict["values"]]
        values = [v for v in values if v["paths"]]
        if len(values) > 1:
            conflicts.append({**conflict, "values": values})
    selection["conflicts"] = conflicts


def restrict_candidates(query, scope, candidates, temporal, *, project_selected=False):
    """Keep all temporal, scope and taxonomy filters. Never introduce a new path."""
    number = single_pr(query)
    if not number:
        return candidates
    documents = temporal["candidates_by_path"]
    eligible = {p: documents[p] for p in candidates if p in documents}
    if project_selected:
        # The caller already resolved the parent. Child labels can differ for one PR.
        filtered = {p: candidates[p] for p, d in eligible.items() if _matches(d, number)}
        restrict_selection(temporal["selection"], filtered)
        return filtered
    scopes = {d["scope"] for d in eligible.values()} - {"", "global"}
    named = {scope} if scope else {s for s in scopes if _mentions(s, query)}
    if not named and (hint := _project_before_pr(query)):
        named = {hint}
    hits = {p: d for p, d in eligible.items() if _matches(d, number)}
    if not named and len({d["scope"] for d in hits.values()}) > 1:
        # The same PR number in multiple projects requires disambiguation.
        hits = {}
    filtered = {
        p: candidates[p]
        for p, d in hits.items()
        if not named
        or d["scope"] in named
        or d["scope"] == "global"
        and any(_mentions(s, d["title"]) for s in named)
    }
    restrict_selection(temporal["selection"], filtered)
    return filtered
