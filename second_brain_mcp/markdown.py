"""Pure Markdown text helpers for memory pages."""

from __future__ import annotations

from pathlib import Path


def title(lines: list[str], page: Path) -> str:
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip()
    return page.stem.replace("-", " ").replace("_", " ").title()


def first_snippet(text: str) -> str:
    for line in text.splitlines():
        clean = line.strip()
        if clean and not clean.startswith("#"):
            return clean[:240]
    return ""


def extract_facts(content: str) -> list[str]:
    facts = []
    for line in content.splitlines():
        clean = line.strip().lstrip("-*").strip()
        if clean:
            facts.append(clean[:240])
        if len(facts) == 5:
            break
    return facts
