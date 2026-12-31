"""A small, non-recursive Markdown renderer for projected wiki text.

All source text goes through HTML escaping. Only the application supplies
tags and destinations. Unrecognized syntax remains plain text.
"""
from html import escape
from itertools import groupby
import re


_STYLE = {"`": "code", "*": "em", "_": "em", "**": "strong", "__": "strong"}
_TOKEN = re.compile(r"\0([0-9]+)\0")
# Each span excludes its own delimiter, even on long unmatched runs.
_INLINE = re.compile(
    r"(`)[^`\n]+`"
    r"|(?<!\*)(\*{1,2})(?=\S)[^*\n]+(?<!\s)\2(?!\*)"
    r"|(?<!\w)(_{1,2})(?=\S)[^_\n]+(?<!\s)\3(?!\w)"
)


def _inline(text: str, *, plain=False) -> str:
    def span(match):
        marker = match[match.lastindex]
        tag = _STYLE[marker]
        value = match[0][len(marker):-len(marker)]
        return value if plain else f"<{tag}>{value}</{tag}>"

    return _INLINE.sub(span, text if plain else escape(text))


def _blocks(content: str, title: str, labels=()):
    lines = iter(content.splitlines())
    first = True
    for raw in lines:
        line = raw.strip()
        if not line:
            yield "", ""
            continue

        heading = re.fullmatch(r"(#{1,6})[ \t]+(.+)", line)
        if first and heading and heading[1] == "#":
            initial = heading[2]
            if labels:
                initial = _TOKEN.sub(lambda item: labels[int(item[1])][0], initial)
            if initial == title:
                first = False
                continue
        first = False

        if fence := re.match(r"`{3,}|~{3,}", line):
            marker = fence[0]
            code = []
            for literal in lines:
                end = literal.strip()
                if end.startswith(marker) and not end.strip(marker[0]):
                    break
                code.append(literal)
            yield "pre", "\n".join(code)
        elif heading:
            yield f"h{max(2, min(4, len(heading[1])))}", heading[2]
        elif re.fullmatch(r"-{3,}|\*{3,}|_{3,}", line):
            yield "hr", ""
        elif bullet := re.match(r"[-*+][ \t]+", line):
            yield "ul", line[bullet.end():]
        elif number := re.match(r"[0-9]{1,9}[.)][ \t]+", line):
            yield "ol", line[number.end():]
        elif line.startswith(">"):
            yield "blockquote", line[1:].lstrip()
        else:
            yield "p", line


def _preserve_mentions(content, links):
    # Keep verified mentions separate from Markdown. Even a title containing
    # formatting or a token-like sequence is displayed as plain text.
    labels = []
    if links:
        chunks, cursor = [], 0
        content = content.replace("\0", "�")
        for i, (start, end, url) in enumerate(links):
            chunks.extend((content[cursor:start], f"\0{i}\0"))
            labels.append((content[start:end], url))
            cursor = end
        content = "".join(chunks) + content[cursor:]
    return content, labels


def markdown_text(content: str, *, title: str, mentions=()) -> str:
    """Use the renderer's block and span rules for searchable text and snippets."""
    content, labels = _preserve_mentions(content, mentions)
    visible = " ".join(text if tag == "pre" else _inline(text, plain=True)
                       for tag, text in _blocks(content, title, labels))
    if labels:
        return _TOKEN.sub(lambda item: labels[int(item[1])][0], visible)
    return visible


def _passage(tag, line):
    return tag in {"p", "blockquote"} and not line.startswith("Related:")


def first_paragraph(content, *, title, mentions):
    """First paragraph or quote in the projected text, using the renderer's blocks."""
    content, labels = _preserve_mentions(content, mentions)
    for tag, group in groupby(_blocks(content, title, labels), key=lambda item: item[0]):
        lines = [text for _, text in group]
        if _passage(tag, lines[0]):
            text = " ".join(_inline(line, plain=True) for line in lines)
            if labels:
                text = _TOKEN.sub(lambda item: labels[int(item[1])][0], text)
            return text if len(text) <= 240 else text[:239].rstrip() + "…"
    return ""


def render_markdown(content: str, *, title: str, links=(), identify_passage=False) -> str:
    """Render the note body, leaving the main heading to the page template."""
    content, labels = _preserve_mentions(content, links)
    parts = []
    for tag, group in groupby(_blocks(content, title, labels), key=lambda item: item[0]):
        lines = (text for _, text in group)
        if tag in {"ul", "ol"}:
            items = "".join(f"<li>{_inline(line)}</li>" for line in lines)
            parts.append(f"<{tag}>{items}</{tag}>")
        elif tag in {"p", "blockquote"}:
            paragraph = list(lines)
            anchor = ""
            if identify_passage and _passage(tag, paragraph[0]):
                anchor = ' id="passage" tabindex="-1"'
                identify_passage = False
            body = " ".join(_inline(line) for line in paragraph)
            parts.append(f"<{tag}{anchor}>{body}</{tag}>")
        elif tag == "pre":
            parts.extend(f"<pre><code>{escape(code)}</code></pre>" for code in lines)
        elif tag == "hr":
            parts.extend("<hr>" for _ in lines)
        elif tag:
            parts.extend(f"<{tag}>{_inline(line)}</{tag}>" for line in lines)
    html = "\n".join(parts)
    if not links:
        return html

    def insert(match):
        if match[1] is None:
            return _TOKEN.sub(lambda item: escape(labels[int(item[1])][0]), match[0])
        label, url = labels[int(match[1])]
        return f'<a href="{escape(url)}">{escape(label)}</a>'

    return re.sub(r"<code>.*?</code>|" + _TOKEN.pattern, insert, html, flags=re.DOTALL)
