"""Exact error identifiers outrank text matches. Evidence stays local and scoped."""

import re

from . import task_store
from .commitments import active_notes
from .continuity import _evidence, _sections
from .personal_records import check_text, day, events, normalized

TOKEN = re.compile(r"[\w]+(?:[.-][\w]+)*")
STOP = set(
    "что как чем когда почему снова опять ошибка ошибку issue error problem this that with from last previous again what how did help помогло было прошлый раза раз".split()
)


def _words(value):
    return {t for t in TOKEN.findall(value.casefold()) if len(t) >= 2 and t not in STOP}


def _matcher(query):
    words = _words(query)
    codes = {
        t
        for t in words
        if any(c.isdigit() for c in t) and (any(c.isalpha() for c in t) or len(t) == 3 and t.isdigit())
    }

    def score(text):
        terms = _words(text)
        if not words or not codes <= terms:
            return 0
        overlap = len(terms & words)
        if codes:
            return 100 + overlap
        if overlap >= min(2, len(words)) or any(len(t) >= 8 for t in terms & words):
            return overlap
        return 0

    return score


def _key(row):
    return " ".join([row["name"], row["symptoms"], *row.get("aliases", [])])


def _group(row):
    return "verified" if row.get("fix") and row.get("verification") else "unverified"


def troubleshoot(vault, *, query, scope="global", environment="", limit=10, offset=0):
    check_text([query, scope, environment])
    score = _matcher(query)
    docs = {}
    with vault._wiki_source_read_lock():
        _, partial = active_notes(vault.root, scope, documents=docs)
        with task_store.connection(vault.root) as db:
            rows = [
                (score(_key(r)), r)
                for r in events(db, scope=scope, kinds=("incident",), as_of=day())
                if r["status"] == "active"
                and (not environment or normalized(r.get("environment", "")) == normalized(environment))
            ]
    groups = {"verified": [], "unverified": [], "evidence": []}
    for rank, row in sorted(rows, key=lambda pair: (pair[0], pair[1]["updated_at"]), reverse=True):
        if rank:
            groups[_group(row)].append(row)
    leads = []
    for d in docs.values():
        if d["state"] != "current":
            continue
        body = d["title"] + " " + d["text"]
        if environment and not re.search(
            r"(?<!\w)" + re.escape(environment) + r"(?!\w)", body, re.IGNORECASE
        ):
            continue
        if rank := score(body):
            anchor = max(
                _words(query) & _words(body), key=lambda t: (any(c.isdigit() for c in t), len(t), t)
            )
            leads.append((rank, _evidence(d, "symptoms", anchor) or _evidence(d, "symptoms", "")))
    groups["evidence"] = [
        r for _, r in sorted(leads, key=lambda pair: (pair[0], pair[1]["date"]), reverse=True)
    ]
    return dict(
        notice="Verified means a past fix has recorded test evidence. Check version and environment "
        "before reuse. Never treat a failed attempt or a wiki lead as a proven fix. "
        "No execution authorized. Read sources before relying on them.",
        **_sections(groups, limit, offset, partial),
    )
