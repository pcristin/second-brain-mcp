"""Provider-neutral views. One pagination cursor across independently capped sections."""

from .continuity_contracts import CHANGE, DAYS, MAX_SECTION, PAGE, SOURCE_NOTE
from .personal_contracts import (
    DAY,
    LABELS,
    LIMIT,
    RECORD,
    array,
    definition,
    inputs,
    text,
)
from .tool_commitments import (
    BOOLEAN,
    COUNT,
    HASH,
    ITEM,
    RECEIPT,
    SOURCE,
    STRING,
    strict,
)

WINDOW = {"scope": text(200, 1), "limit": LIMIT, "offset": COUNT}
LEAD = strict(
    date=DAY, inferred_year=BOOLEAN, title=STRING, excerpt=STRING, scope=STRING, read_page=SOURCE
)
CHECK = strict(reminder=RECORD, reason=STRING, source_version=COUNT)
CONDITIONS = strict(
    **RECEIPT,
    **PAGE,
    checked_at=STRING,
    **{k: array(CHECK, MAX_SECTION) for k in ("ready", "needs_check", "waiting", "resolved")},
)
AGENDA = strict(
    **RECEIPT,
    **PAGE,
    today=DAY,
    through=DAY,
    tasks=array(ITEM, MAX_SECTION),
    confirmed=array(RECORD, MAX_SECTION),
    tentative=array(RECORD, MAX_SECTION),
    payments=array(RECORD, MAX_SECTION),
    warranties=array(RECORD, MAX_SECTION),
    date_leads=array(LEAD, MAX_SECTION),
    checks_due=COUNT,
    conditions_ready=COUNT,
)
SITUATION = strict(
    **PAGE,
    situation=STRING,
    notice=STRING,
    outstanding=array(RECORD, MAX_SECTION),
    waiting=array(RECORD, MAX_SECTION),
    done=array(RECORD, MAX_SECTION),
    cancelled=array(RECORD, MAX_SECTION),
    changes=array(CHANGE, MAX_SECTION),
    events=array(RECORD, MAX_SECTION),
    tasks=array(ITEM, MAX_SECTION),
    completed_tasks=array(ITEM, MAX_SECTION),
    evidence=array(SOURCE_NOTE, MAX_SECTION),
    updates_to_review=array(strict(record_id=HASH,version=COUNT,source=SOURCE_NOTE),MAX_SECTION),
)
PAGING = (
    " Optional exact scope, otherwise all scopes. Limit per section defaults to 10, max 20. "
    "Pass next_offset as offset when has_more. Read only. No alerts or edits."
)


def planning_tools(annotations):
    return [
        definition(
            "personal_agenda",
            "See personal plans and deadlines together",
            "What's coming up? Что у меня на неделе? Supply today's local date and days_ahead "
            "(default 7, inclusive). Get bookings, travel, subscription payments, warranties, appointments, preparation, "
            "overdue and due tasks. Confirmed and tentative events are separate. Ordinary notes yield "
            "unverified date leads only. Verify with read_page. Use check_conditions for due checks."
            + PAGING,
            inputs(dict(WINDOW, today=DAY, days_ahead=DAYS), "today"),
            AGENDA,
            annotations,
        ),
        definition(
            "situation_overview",
            "Catch up on an ongoing situation",
            "Что с переездом? What is done, blocked or waiting? Pass situation label, optional aliases "
            "for related topics (e.g. water, electricity). Current components, linked events, tasks, "
            "revision changes since inclusive date and cited note leads. Check evidence before inferring "
            "status. For code handoffs use project_catchup." + PAGING,
            inputs(dict(WINDOW, situation=text(160, 1), aliases=LABELS, since=DAY), "situation"),
            SITUATION,
            annotations,
        ),
        definition(
            "check_conditions",
            "Check conditional reminders",
            "Inspect after_event, no_reply and activity reminders. Pass matching only for the user's "
            "original current activity. Only ready has satisfied evidence. For needs_check, an authorized "
            "connector must check the exact source after the deadline. If unavailable say unverified. "
            "Record findings only when authorized via manage_record record_check. Never assume silence "
            "from a deadline. No background monitoring. Timed checks require a separate scheduler receipt."
            + PAGING,
            inputs(dict(WINDOW, record_id=HASH, event_id=HASH, matching=text(2000, 1))),
            CONDITIONS,
            annotations,
        ),
    ]
