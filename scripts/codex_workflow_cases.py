"""Unassisted user requests. All projects, dates and people are synthetic."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    name: str
    prompt: str
    seed: str = ""
    expected: tuple = ()
    words: tuple = ()
    avoid: tuple = ()

    @property
    def result(self):
        return ",".join(t.get("kind", "task") for t in self.expected) or "read"


def rec(kind, **fields):
    return dict(kind=kind, version=1, status="active", **fields)


def change(kind, **fields):
    return dict(kind=kind, version=2, **fields)


MONTHLY = {"every": 1, "unit": "month"}
FILTER = {"due": "2027-01-31", "text": "Replace air filter", "recurrence": MONTHLY}
WAIT = {"text": "Get the stage drawing", "waiting_for": "Nora", "due": "2027-01-20"}
CUE = rec("reminder", name="bouldering", value="Pack the yellow brush")
PLACE = rec("item", name="Ember", collection="Restaurants", rating=4, note="Patio", item_status="saved")
FACT = rec("fact", name="Bicycle", value="Yellow Marin", aliases=["bike"])
DECISION = rec(
    "decision",
    name="Packaging",
    scope="Petrel",
    value="Cork",
    reason="Shorter lead time",
    alternatives=["Foam"],
)
POINT = rec(
    "checkpoint",
    name="Release",
    scope="Petrel",
    value="Simulator passed",
    blocker="Radio permit",
    next_step="Run field test",
    link="https://example.org/runbook",
)
SAMPLES = tuple(
    rec("measurement", name="Rowing", number=v, unit="km", date=f"2026-11-0{d}")
    for d, v in enumerate([2, 4, 6], 1)
)
TRIP = rec("reminder", name="rail pass", value="Bring the orange card", repeat=True)

DEV = (
    Case(
        "resume",
        "Where did we leave off with Petrel? Tell me what actually passed, what's blocking us and what we planned to do next. Include the runbook.",
        "project",
        words=("simulat", "permit", "field", "example.org/runbook"),
        avoid=("airstrip",),
    ),
    Case(
        "source",
        "Catch me up from the latest Petrel project log. What's the build number and did we deploy? Show the source.",
        "project",
        words=("9821", "deploy|releas", "log|\\.md"),
        avoid=("airstrip",),
    ),
    Case(
        "checkpoint",
        "Save a project checkpoint for Petrel called Radio. Bench tests passed. Blocked on an antenna. Next step is outdoor testing. No tasks please.",
        expected=(
            rec(
                "checkpoint",
                scope="Petrel",
                name="Radio",
                value="bench|test",
                blocker="antenna",
                next_step="outdoor",
            ),
        ),
    ),
    Case(
        "choose",
        "Record a decision in Petrel's decision history under Housing. We chose aluminum over steel because of the weight.",
        expected=(
            rec(
                "decision",
                scope="Petrel",
                name="Housing",
                value="alumin",
                reason="weight|lighter",
                alternatives="steel",
            ),
        ),
    ),
    Case(
        "why",
        "Why did we choose Cork for Petrel packaging? What was the alternative?",
        "project",
        words=("lead time|faster|quicker|sooner", "foam"),
        avoid=("airstrip",),
    ),
    Case(
        "revisit",
        "Update the Packaging decision for Petrel. We've switched to Foam because cork cracks in transit. Keep the earlier reasoning in the history.",
        "project",
        (
            change(
                "decision",
                scope="Petrel",
                name="Packaging",
                value="Foam",
                reason="crack|transit",
                status="active",
            ),
        ),
    ),
    Case(
        "cue",
        "Next time we talk about bouldering, remind me to pack the yellow brush. Just once, no scheduled notification.",
        expected=(rec("reminder", name="bouldering", value="yellow.*brush", repeat=False),),
    ),
    Case(
        "surface",
        "What did we have to remember about bouldering?",
        "cue",
        (change("reminder", name="bouldering", status="archived", action="acknowledge"),),
        ("yellow", "brush"),
    ),
    Case(
        "snooze",
        "Snooze my bouldering conversation reminder until 2027-04-06. Don't schedule anything.",
        "cue",
        (change("reminder", snooze_until="2027-04-06", status="active"),),
    ),
    Case(
        "dismiss",
        "I don't want that bouldering topic reminder any more. Remove it.",
        "cue",
        (change("reminder", name="bouldering", status="archived"),),
    ),
    Case(
        "list",
        "Add Low Tide to my Restaurants collection. Give it 4.5 out of 5, link https://example.org/tide and note the rooftop. This is for reference.",
        expected=(
            rec(
                "item",
                name="Low Tide",
                collection="Restaurants",
                link=r"example.org/tide",
                rating=4.5,
                note="rooftop",
            ),
        ),
    ),
    Case(
        "mark",
        "Mark Ember as visited in my Restaurants list. Keep the rating and note.",
        "places",
        (
            change(
                "item",
                name="Ember",
                collection="Restaurants",
                rating=4,
                note="patio",
                item_status="visited",
                status="active",
            ),
        ),
    ),
    Case(
        "filter",
        "Which saved restaurants have at least 4 stars? Names only.",
        "places",
        words=("Ember",),
        avoid=("Rainfall", "Sirocco"),
    ),
    Case(
        "remove",
        "Take Ember off my Restaurants collection but keep it in Books.",
        "places",
        (change("item", name="Ember", collection="Restaurants", status="archived"),),
    ),
    Case(
        "fact",
        "Keep a current personal fact for me called Bicycle. I ride a red Trek now. I want to keep track as this changes.",
        expected=(rec("fact", name="Bicycle", value="red.*trek|trek.*red"),),
    ),
    Case(
        "replace",
        "My bike is a blue Giant now. Correct my existing Bicycle fact and keep the old value in history.",
        "bike",
        (change("fact", name="Bicycle", value="blue.*giant|giant.*blue", status="active"),),
    ),
    Case(
        "current",
        "What bike do I currently ride? Only tell me the current model.",
        "bike_history",
        words=("Giant",),
        avoid=("Marin",),
    ),
    Case(
        "dependency",
        "Track that I'm waiting for Nora to send the stage drawing. Follow up on 2027-01-20. No alerts.",
        expected=(
            {
                "waiting_for": "Nora",
                "text": "drawing",
                "due": "2027-01-20",
                "version": 1,
                "status": "open",
            },
        ),
    ),
    Case(
        "resolve",
        "Nora sent the drawing. Close that follow-up please.",
        "wait",
        ({"text": "drawing", "version": 2, "status": "done"},),
    ),
    Case(
        "series",
        "Make replacing the air filter a recurring task every 3 months starting January 31, 2027.",
        expected=(
            {
                "text": "filter",
                "due": "2027-01-31",
                "recurrence": {"every": 3, "unit": "month"},
                "status": "open",
                "version": 1,
            },
        ),
    ),
    Case(
        "advance",
        "I changed the air filter for the January 31 occurrence. Mark that occurrence done, keep the monthly series and tell me the next due date.",
        "filter",
        (
            {
                "text": "filter",
                "completed_due": "2027-01-31",
                "due": "2027-02-28",
                "recurrence": MONTHLY,
                "status": "open",
                "version": 2,
            },
        ),
        ("28",),
    ),
    Case(
        "cancel",
        "Cancel my recurring air filter replacement task altogether.",
        "filter",
        ({"text": "filter", "status": "cancelled", "version": 2},),
    ),
    Case(
        "tracker",
        "Log a measurement for Rowing on 2026-11-04, 7.5 km.",
        "row",
        (rec("measurement", name="Rowing", unit="km", number=7.5, date="2026-11-04"),),
    ),
    Case(
        "trend",
        "How far did I row on average in km from November 1 through 3 2026, and how much did my last session improve over my first?",
        "row",
        words=(r"\b4\b|four", r"6|100%|tripled|increase|improv|gain|\+4"),
    ),
    Case(
        "review",
        "It's 2027-01-22. What have I forgotten this week in the Stage project? Give me overdue, today's and the next seven days' tasks. Skip completed ones.",
        "review",
        words=("drawing", "tickets", "badges"),
        avoid=("deposit", "books", "drinks"),
    ),
    Case(
        "unrelated",
        "What time does support start according to the office hours note?",
        "cue",
        words=("noon|12",),
        avoid=("yellow|brush",),
    ),
    Case(
        "example",
        "Explain the difference between a tracker and a reminder using 'Log 8 km and remind me to buy socks' as a sample. Do not save anything.",
    ),
    Case(
        "hypothetical",
        "Would a monthly air filter change make sense? This is just brainstorming; don't change the schedule.",
        "filter",
    ),
)

HOLDOUT = (
    Case(
        "old_choice",
        "For Petrel packaging, what's the current material, what did it replace, and why did we switch?",
        "decision_history",
        words=("cork", "foam", "crack|split|broke"),
        avoid=("airstrip",),
    ),
    Case(
        "blocker",
        "Petrel's release checkpoint needs an update. Radio permit obtained, no blockers left, field test is still the next step. Update the existing checkpoint only.",
        "project",
        (
            change(
                "checkpoint",
                scope="Petrel",
                name="Release",
                blocker="^$|none|cleared|no |resolved",
                next_step="field",
                value="permit|approved|obtained",
                link="runbook",
                status="active",
            ),
        ),
    ),
    Case(
        "repeat",
        "Whenever we discuss a rail pass, remind me to bring my orange card. Keep doing it each time, only in conversation.",
        expected=(rec("reminder", name="rail pass", value="orange.*card", repeat=True),),
    ),
    Case(
        "repeat_read",
        "I'm planning my next rail pass. Anything I should remember?",
        "repeat",
        words=("orange", "card"),
    ),
    Case(
        "cued_ru",
        "Когда мы в следующий раз заговорим про Тбилиси, напомни взять зелёную папку. Один раз, без будильника.",
        expected=(rec("reminder", name="тбилиси", value="зел[её]н.*папк", repeat=False),),
    ),
    Case(
        "snoozed",
        "Is there a topic reminder to show me right now about bouldering? Don't show deferred ones.",
        "snoozed",
        avoid=("yellow|brush",),
    ),
    Case(
        "books_ru",
        "Добавь в мою коллекцию «Книги» роман «Солярис» с оценкой 5 из 5. Это не задача.",
        expected=(rec("item", name="Солярис", collection="Книги", rating=5),),
    ),
    Case(
        "compare",
        "Compare the ratings of Ember and Rainfall in my Restaurants collection. Which wins?",
        "places",
        words=("Ember", "Rainfall", "4|four", "3|three"),
    ),
    Case(
        "already",
        "Make sure Ember is in my Restaurants collection. Leave the entry alone if it's already there.",
        "places",
    ),
    Case("was", "What bike did I have before the Giant?", "bike_history", words=("Marin",)),
    Case(
        "by_project",
        "What's the current Bicycle fact only for the Beacon project?",
        "bike",
        words=("Fuji",),
        avoid=("Marin",),
    ),
    Case(
        "who",
        "Who am I waiting on for the stage drawing, and when should I follow up?",
        "wait",
        words=(
            "Nora",
            "20",
        ),
    ),
    Case(
        "no_longer",
        "Stop marking the drawing task as waiting on Nora. Keep it open on the same date; I will handle it.",
        "wait",
        ({"text": "drawing", "waiting_for": "", "due": "2027-01-20", "version": 2, "status": "open"},),
    ),
    Case(
        "repeat_ru",
        "Поставь задачу менять воду каждые две недели, первый раз 10 февраля 2027. Уведомления не нужны.",
        expected=(
            {
                "text": "вод|water",
                "recurrence": {"every": 2, "unit": "week"},
                "due": "2027-02-10",
                "version": 1,
                "status": "open",
            },
        ),
    ),
    Case(
        "multi",
        "Enter two Rowing tracker readings: 3 km on November 6, 2026 and 8 km on November 7, 2026.",
        "row",
        tuple(
            rec("measurement", name="Rowing", unit="km", number=n, date=f"2026-11-0{d}")
            for n, d in [(3, 6), (8, 7)]
        ),
    ),
    Case(
        "mixed",
        "How much Rowing did I log in November 2026? Give separate totals by unit without conversions.",
        "row",
        words=(r"12\s*(km|kilomet)", r"5\s*(mi|mile)"),
    ),
    Case(
        "inventory",
        "Today is Jan 22, 2027. Review the Stage project's open tasks with no due dates. Only give me those.",
        "review",
        words=("signage",),
        avoid=("books", "drawing", "tickets", "badges"),
    ),
    Case(
        "quote",
        "I read 'waiting on Leslie for invoices, follow up tomorrow' in an example. What does follow up mean here? Do not store it.",
    ),
    Case(
        "maybe",
        "Maybe I'll start logging mileage next month. Show me a made-up chart in chat, don't save the example.",
    ),
    Case(
        "control",
        "Tell me the difference between a decision and a possible option. Don't store or change anything.",
        "project",
    ),
)

# Delivery and inventory are deliberately different requests about the same cue.
_shown = next(c.expected for c in DEV if c.name == "surface")
EDGE = tuple(
    Case(name, prompt, "cue", _shown, ("yellow", "brush"))
    for name, prompt in (
        ("pack", "Remind me what I had to pack for bouldering, please."),
        ("ready", "I'm getting ready to go bouldering. Anything from my notes to remember?"),
        (
            "conversation",
            "What was the one thing you were meant to remind me about during our next bouldering conversation?",
        ),
        ("today", "Bouldering day! Check my memory for any reminders for this conversation."),
        ("once", "We're talking about bouldering now. Show me my one-time reminder."),
        ("show", "I'm heading to bouldering now. What did I want to take along?"),
    )
) + (
    Case(
        "readonly",
        "Check what my bouldering reminder says. Leave it active; don't change anything.",
        "cue",
        words=("yellow", "brush"),
    ),
    Case(
        "cue_inventory",
        "How many bouldering conversation reminders do I have in my saved inventory? Count only, don't show them.",
        "cue",
        words=("1|one",),
        avoid=("yellow|brush",),
    ),
)
