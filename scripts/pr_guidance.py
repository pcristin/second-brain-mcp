"""Offer feedback on PR descriptions without logging their contents."""

import json
import os
from pathlib import Path
import re


SECTIONS = {
    "what changes and why": "What changes and why — explain the problem, the outcome and the limits of this change.",
    "how to verify": "How to verify — give a reproducible example, expected result and tests run.",
    "privacy and compatibility": "Privacy and compatibility — describe any impact on access, data or upgrades.",
}


def suggestions(body: str | None) -> list[str]:
    """Check the template structure. Reviewers still judge the substance."""
    answered = set()
    section = ""
    fence = ""
    checked = 0
    unchecked = False
    for line in re.sub(r"<!--.*?(?:-->|$)", "", body or "", flags=re.DOTALL).splitlines():
        line = line.strip()
        if fence:
            if line.startswith(fence) and not line.strip(fence[0]):
                fence = ""
            continue
        if opening := re.match(r"^`{3,}|^~{3,}", line):
            # A backtick in the info string rules out a backtick fence.
            if line.startswith("~") or "`" not in line[opening.end():]:
                fence = opening.group()
                continue
        if heading := re.match(r"^#{1,2}\s+(.+)", line):
            section = heading[1].rstrip("# ").casefold()
            continue
        if checkbox := re.match(r"^[-*+]\s+\[([ xX])\]\s+", line):
            if section == "privacy and compatibility":
                if checkbox[1] == " ":
                    unchecked = True
                else:
                    checked += 1
                continue
            line = line[checkbox.end():]
        if re.search(r"\w", line) and line.casefold().strip(" .:-") not in {"tbd", "todo", "tba"}:
            answered.add(section)

    feedback = [hint for section, hint in SECTIONS.items() if section not in answered]
    if unchecked or checked < 2:
        feedback.append("Complete both privacy checklist items after reviewing the diff and history.")
    return feedback


def main() -> None:
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    feedback = suggestions(event["pull_request"].get("body"))
    # Only fixed messages may reach the runner command stream and Markdown summary.
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        print("## Pull request guidance", file=summary)
        if not feedback:
            print("The template is complete. Reviewers still check scope and evidence.", file=summary)
        for message in feedback:
            print(f"::warning::{message}")
            print(f"- {message}", file=summary)


if __name__ == "__main__":
    main()
