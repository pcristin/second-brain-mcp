"""Markdown frontmatter parsing and rendering helpers."""

from __future__ import annotations

import json
import re
from typing import Any


def strip_frontmatter(text: str) -> str:
    bounds = _frontmatter_bounds(text)
    if bounds is None:
        return text
    _, end, newline = bounds
    return text[end + len(newline + "---" + newline) :]


def parse_frontmatter(text: str, *, strict: bool = False) -> dict[str, str] | None:
    """Optionally require unique scalar keys in the vault's flat header format."""
    bounds = _frontmatter_bounds(text)
    if bounds is None:
        return None
    start, end, _ = bounds
    values: dict[str, str] = {}
    for line in text[start:end].splitlines():
        if strict and (not line.strip() or line.lstrip().startswith(("#", "- "))):
            continue
        if strict and (line[0].isspace() or ":" not in line):
            return None
        if ":" in line:
            key, value = line.split(":", 1)
            key = key.strip()
            if strict and (key in values or not re.fullmatch(r"[a-z][a-z0-9_]*", key)):
                return None
            values[key] = yaml_unquote(value.strip())
    return values


def frontmatter_value(text: str, field: str) -> str | None:
    """Read one scalar with the same quoting and last-key semantics as the full parser."""
    bounds = _frontmatter_bounds(text)
    if bounds is None:
        return None
    start, end, _ = bounds
    for line in reversed(text[start:end].splitlines()):
        if field in line:
            key, sep, value = line.partition(":")
            if sep and key.strip() == field:
                return yaml_unquote(value.strip())
    return None


def _frontmatter_bounds(text: str) -> tuple[int, int, str] | None:
    newline = "\r\n" if text.startswith("---\r\n") else "\n"
    opening = "---" + newline
    if not text.startswith(opening):
        return None
    metadata_start = len(opening)
    delimiter = newline + "---" + newline
    metadata_end = text.find(delimiter, metadata_start)
    if metadata_end < 0:
        return None
    return metadata_start, metadata_end, newline


def _frontmatter_parts(text: str) -> tuple[str, str, str, str] | None:
    """Split one LF or CRLF frontmatter block without normalizing source text."""
    bounds = _frontmatter_bounds(text)
    if bounds is None:
        return None
    metadata_start, metadata_end, newline = bounds
    return (
        text[:metadata_start],
        text[metadata_start:metadata_end],
        text[metadata_end:],
        newline,
    )


def yaml_scalar(value: Any) -> str:
    text = str(value)
    if re.match(r"^[A-Za-z0-9][A-Za-z0-9 _./-]*$", text) and text.lower() not in {"true", "false", "null", "none"}:
        return text
    return json.dumps(text, ensure_ascii=False)


def yaml_unquote(value: str) -> str:
    if value.startswith('"') and value.endswith('"'):
        try:
            parsed = json.loads(value)
            return str(parsed)
        except json.JSONDecodeError:
            return value
    return value
