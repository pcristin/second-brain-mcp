"""A disposable Moon Garden collection for the browser's search demo."""
from pathlib import Path


def populate(root: Path) -> None:
    """Expand the single decision created by view_wiki.demo in a temporary wiki."""
    wiki = root / "wiki"
    decision = wiki / "decisions/2026-04-18-moon-garden-markers.md"
    newer = "decisions/2026-06-01-moonflower-clips"
    text = decision.read_text(encoding="utf-8").replace(
        "created: 2026-04-18\n", "created: 2026-04-18\nvalid_from: 2026-04-18\n"
        f"valid_until: 2026-06-01\nsuperseded_by: wiki/{newer}.md\n")
    decision.write_text(text + "\nThe volunteers recorded their observations in "
                        "[[Field notes from the dusk trial]].\n", encoding="utf-8")

    def add(name, title, kind, date, body, *, scope="garden", history=""):
        path = wiki / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        trust = "trust_zone: reviewed\n" if kind == "source" else ""
        with path.open("x", encoding="utf-8") as page:
            page.write(f"""---
title: {title}
type: {kind}
status: active
created: {date}
privacy: personal
scope: {scope}
{trust}{history}---
# {title}

{body.strip()}
""")

    add(newer, "Ribbed clips for moonflowers", "decision", "2026-06-01", """
> Use ribbed clips on moonflower stakes so volunteers can feel the rows without snagging their gloves.

## What changed

The corners of the old markers caught on knitted gloves. A rounded clip with
three raised ridges is easy to recognize and stays put on a windy night.
""", scope="global", history=f"valid_from: 2026-06-01\nsupersedes: {decision.relative_to(root).as_posix()}\n")

    add("sources/dusk-trial", "Field notes from the dusk trial", "source", "2026-04-16", """
At sunset we gave each volunteer a pair of gloves. We asked them to find
the moonflower row first by the paint on the stakes and then by touch.

> I could feel the corners before I could see the paint.

## What we saw

Two volunteers mistook green labels for blue. All six could tell the triangle
from the circle by touch. We took these notes to the meeting on [[Moon garden markers]].
""", scope="global")

    add("projects/evening-rounds", "Evening rounds", "project", "2026-04-19", """
Meet at the potting bench just before sunset. The canvas bag holds a pair of gloves,
a pencil and spare stakes for the first two rows. Start at the arch while there
is still enough light to see the low branches.

1. Check the shapes against [[Moon garden markers]].
2. Press loose stakes back into the soil.
3. Leave the tally sheet under the watering can.
""", scope="global")

    add("decisions/2026-04-24-path-lights", "Shielding the path lights", "decision", "2026-04-24", """
Point each lamp down at the gravel. A small copper hood keeps direct light
off the flowers and leaves the steps visible from the gate.

We tested the idea with a folded card. See [[Moths at the west trellis]].
""")

    add("ideas/scent-trail", "A path marked by scent", "idea", "2026-04-25", """
Grow a pot of lemon verbena at the fork and mint beside the bench.
Visitors could follow the path by brushing a leaf at each turn.

Try the two pots on [[The lantern walk]] before planting a longer trail.
""")

    add("notes/flores-de-noche", "Flores de noche", "log", "2026-04-26", """
Al caer la tarde, la primera flor se abrió junto al banco. Desde el sendero
se veía una estrella blanca entre las hojas.

Al volver, contamos siete flores y una polilla de alas plateadas.
""")

    add("projects/lantern-walk", "The lantern walk", "project", "2026-04-27", """
Start at the gate as the first flowers open. Walk slowly to the far bench
and wait for the moths to settle on the trellis. On the way back, stop under
the arch to see how many buds have opened since sunset.

## Before the walk

- Route through each bed — [[Planting map]]
- Seed varieties — [[Seed library ledger]]
- Fit the copper hoods as shown in [[Shielding the path lights]].
""")

    # Both maps have the same title. The walk leaves the choice to the reader.
    add("projects/maps/north-bed", "Planting map", "project", "2026-03-12", """
The north bed runs from the gate to the rain barrel. Moonflowers climb the
iron arch. Leave a gap beside the barrel for the watering cans.
""")
    add("projects/maps/south-bed", "Planting map", "project", "2026-03-13", """
The south bed faces the bench. Night phlox fills the front row, with a strip
of pale gravel between the last plant and the west trellis.
""")

    add("sources/west-trellis", "Moths at the west trellis", "source", "2026-04-23", """
Three moths circled the uncovered lamp until we shaded it with a folded card.
Within minutes two moved to the open flowers on the trellis.

The third stayed on the underside of a leaf until we packed up.
""")
