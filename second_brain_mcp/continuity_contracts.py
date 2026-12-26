"""Structured, read-only tool contracts for project and periodic reviews."""

from .personal_contracts import (
    DAY,
    LIMIT,
    RECORD,
    array,
    choice,
    definition,
    inputs,
    text,
)
from .tool_commitments import BOOLEAN, COUNT, ITEM, RECEIPT, SOURCE, STRING, strict

MAX_SECTION = 20
PAGE = {"partial": BOOLEAN, "has_more": BOOLEAN, "next_offset": COUNT}
SOURCE_NOTE = strict(
    title=STRING,
    kind=STRING,
    date=STRING,
    status=STRING,
    association=STRING,
    scope=STRING,
    excerpt=STRING,
    read_page=SOURCE,
)
CHANGE = inputs({"previous": RECORD, "current": RECORD}, "current")
CATCHUP = strict(
    project=STRING,
    scope=STRING,
    resolution=choice("resolved", "scope", "ambiguous", "missing"),
    checkpoints=array(RECORD, MAX_SECTION),
    checkpoint_changes=array(CHANGE, MAX_SECTION),
    reviews=array(
        strict(
            head=STRING,
            publication=choice("draft", "published", "unverified"),
            verdict=choice("approved", "changes_requested"),
            date=STRING,
            baseline=BOOLEAN,
            read_page=SOURCE,
        ),
        MAX_SECTION,
    ),
    decisions=array(RECORD, MAX_SECTION),
    prior_decisions=array(RECORD, MAX_SECTION),
    open_tasks=array(ITEM, MAX_SECTION),
    evidence=array(SOURCE_NOTE, MAX_SECTION),
    historical_evidence=array(SOURCE_NOTE, MAX_SECTION),
    related=array(SOURCE_NOTE, MAX_SECTION),
    **PAGE,
    notice=STRING,
)
SECTIONS = ("overdue", "due_today", "upcoming", "undated", "waiting", "recently_completed")
REVIEW = strict(
    **RECEIPT,
    today=DAY,
    through=DAY,
    since=DAY,
    **PAGE,
    open_count=COUNT,
    **{name: array(ITEM, MAX_SECTION) for name in SECTIONS},
)
DAYS = {"type": "integer", "minimum": 0, "maximum": 3660}


def review_tools(annotations):
    return [
        definition(
            "project_catchup",
            "Resume a project or explain a decision",
            "Where did we leave off? Get current project checkpoints, decisions with rationale, open tasks "
            "and recent cited notes. Use project name, alias, ID, path or scope. Registered projects include "
            "member notes across scopes. Add the exact project scope to narrow. Use topic='PR #42' for "
            "exact PR handoff (also filters tasks), since for "
            "recent changes, history=true for checkpoint changes, prior choices and explicit PR review "
            "verdicts including the last pre-window day as baseline. Current checkpoints "
            "remain visible. Read cited pages to verify. Related titles are only leads. "
            "Limit per section defaults to 6, capped at 20. Pass next_offset as offset when has_more. "
            "Use project_briefing for verified claims.",
            inputs(
                {
                    "project": text(4096, 1),
                    "scope": text(200, 1),
                    "topic": text(200, 1),
                    "since": DAY,
                    "history": BOOLEAN,
                    "limit": LIMIT,
                    "offset": COUNT,
                },
                "project",
            ),
            CATCHUP,
            annotations,
        ),
        definition(
            "periodic_review",
            "Review deadlines and outstanding commitments",
            "What am I forgetting? Review overdue, due today, upcoming, waiting and undated open work "
            "plus recent completions. Supply today's local date. days_ahead and days_back default to 7. "
            "Waiting may overlap other buckets. Limit per section defaults to 10, capped at 20. "
            "Pass next_offset as offset when has_more. Only tracked work. No alerts or changes.",
            inputs(
                {
                    "today": DAY,
                    "scope": text(200, 1),
                    "days_ahead": DAYS,
                    "days_back": DAYS,
                    "limit": LIMIT,
                    "offset": COUNT,
                },
                "today",
            ),
            REVIEW,
            annotations,
        ),
    ]
