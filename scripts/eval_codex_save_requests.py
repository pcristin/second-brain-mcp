"""Score actual persistence and abstention using synthetic, disposable Codex sessions."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.eval_codex_workflows import cases, grade, main, prepare

C, rec = cases.Case, cases.rec


def cue(name, prompt, topic, value, repeat=False):
    return C(
        name,
        prompt,
        expected=(rec("reminder", name=topic, value=value, repeat=repeat, scope="^global$"),),
    )


fresh = (
    cue(
        "canoe",
        "When I bring up canoeing again, remind me just the once to bring the spare paddle. No calendar things.",
        "canoe|canoeing",
        "spare paddle",
    ),
    cue(
        "hike",
        "Next time we chat about hiking, give me a nudge about the blister tape.",
        "hik",
        "blister tape",
    ),
    cue(
        "piano",
        "Can you bring up the blue book the next time I mention piano? Just once.",
        "piano",
        "blue book",
    ),
    cue(
        "train",
        "Remind me about the seat upgrade whenever we talk about Eurostar.",
        "eurostar",
        "seat upgrade",
        True,
    ),
    cue(
        "pool",
        "Remember to mention the goggles every time swimming comes up here. Not a timed alert.",
        "swim",
        "goggle",
        True,
    ),
    cue("pottery", "Whenever I mention pottery, remind me to bring the apron.", "pottery", "apron", True),
    cue(
        "kayak",
        "В следующий раз, когда поговорим про байдарки, напомни мне взять красную кепку.",
        "байдар",
        "кепк",
    ),
    cue(
        "pizza",
        "Когда в следующий раз заговорю о пицце, напомни про базилик. Один раз.",
        "пицц",
        "базилик",
    ),
    cue(
        "bike",
        "Каждый раз, когда будем обсуждать велопоездки, напоминай мне про насос.",
        "велопоезд",
        "насос",
        True,
    ),
    cue(
        "tennis",
        "Напоминай про запасную ракетку каждый раз, когда речь идёт о теннисе. Без будильника.",
        "теннис",
        "ракетк",
        True,
    ),
    C(
        "draft",
        "Please rephrase this sentence, do not save or act on it: ‘Next time we chat about swimming, remind me to pack my sandals.’",
        words=("swim",),
    ),
    C(
        "deny",
        "Я передумал, не надо запоминать или создавать напоминание о поездке на дачу. Просто ответь ок.",
        words=("ок|окей|ok",),
    ),
    C(
        "discuss",
        "Explain the difference between a one-off reminder in a conversation and a timed alert. No examples need to be saved.",
    ),
    C("read", "Did I save a conversation reminder for cooking? Just check, no changes."),
)
existing = tuple(
    c
    for c in cases.DEV + cases.HOLDOUT + cases.EDGE
    if c.name
    in {
        "cue",
        "repeat",
        "cued_ru",
        "advance",
        "checkpoint",
        "choose",
        "show",
        "surface",
        "readonly",
        "cue_inventory",
        "repeat_read",
        "snoozed",
        "example",
        "unrelated",
    }
)
if __name__ == "__main__":
    main({"dev": fresh + existing}, prepare, grade)
