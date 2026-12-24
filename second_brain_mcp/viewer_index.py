"""Read-only search and navigation over the scopes selected by the vault owner."""
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re

from .wiki_reader import _open_page, _plain, _project, _snapshot, _targets


PAGE_SIZE = 6
_EXCERPT = 180


def _body(source, pages, targets):
    content = _project(source, pages, targets, browse=True).content
    heading, _, rest = content.lstrip().partition("\n")
    if heading.rstrip() == "# " + source.reference["title"]:
        content = rest
    return _plain(re.sub(r"(?m)^[ \t]*(?:#{1,6}|>|[-*+])[ \t]+", "", content))


def _snippet(body: str, term: str) -> str:
    if len(body) <= _EXCERPT:
        return body
    folded = body.casefold()
    position = folded.find(term)
    # A casefold match offset can differ from the original text offset (ß → ss).
    if position > 0 and len(body) != len(folded):
        cursor = 0
        for index, char in enumerate(body):
            cursor += len(char.casefold())
            if cursor > position:
                position = index
                break
    left = max(0, min(40, _EXCERPT - len(term)))
    start = max(0, min(position - left, len(body) - _EXCERPT))
    if start and body[start - 1] != " ":
        space = body.find(" ", start, position)
        if space >= 0:
            start = min(space + 1, len(body) - _EXCERPT)
    end = start + _EXCERPT
    if end < len(body) and body[end] != " ":
        space = body.rfind(" ", max(position + len(term), end - 32), end)
        if space >= 0:
            end = space
    return ("…" if start else "") + body[start:end].strip() + ("…" if end < len(body) else "")


@dataclass(frozen=True)
class ViewerIndex:
    """Search filters can narrow the owner allowlist but cannot expand it."""

    root: Path
    scopes: tuple[str, ...]

    def __post_init__(self):
        if (not isinstance(self.scopes, tuple) or not self.scopes
                or any(not isinstance(s, str) or not s.strip() or not s.isprintable() for s in self.scopes)
                or len(set(self.scopes)) != len(self.scopes)):
            raise ValueError("invalid_scope")

    def search(self, query: str = "", scope: str = "", kind: str = "", page: int = 1) -> dict:
        if scope != "" and scope not in self.scopes:
            raise ValueError("invalid_scope")
        if type(page) is not int or page < 1:
            raise ValueError("invalid_page")
        if not isinstance(query, str) or not isinstance(kind, str):
            raise ValueError("invalid_search")
        term = _plain(query).casefold()
        with _snapshot(self.root, self.scopes) as pages:
            targets = _targets(pages, browse=True)
            # Each bucket retains the snapshot's path order. A blank search
            # needs body projection only for the six snippets on this page.
            kinds = set()
            exact, titles, bodies = [], [], []
            for path, source in pages.items():
                ref = source.reference
                kinds.add(ref["page_type"])
                if (scope and source.scope != scope) or (kind and ref["page_type"] != kind):
                    continue
                title = _plain(ref["title"]).casefold()
                if term == title:
                    exact.append(path)
                elif term in title:
                    titles.append(path)
                elif term in _body(source, pages, targets).casefold():
                    bodies.append(path)

            matches = exact + titles + bodies
            total = len(matches)
            count = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
            page = min(page, count)
            start = (page - 1) * PAGE_SIZE
            items = []
            for path in matches[start:start + PAGE_SIZE]:
                source = pages[path]
                snippet = _snippet(_body(source, pages, targets), term)
                items.append({**source.reference, "scope": source.scope, "snippet": snippet})
            return {
                "total": total, "items": items,
                "page": page, "pages": count, "types": sorted(kinds),
                "revision": hashlib.sha256("\0".join(matches).encode()).hexdigest(),
            }

    def open_page(self, path: str, *, expected_content_sha256: str) -> dict:
        return _open_page(self.root, self.scopes, path, expected_content_sha256, browse=True)
