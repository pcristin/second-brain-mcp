"""Read-only search and navigation over the scopes selected by the vault owner."""
from dataclasses import dataclass
from datetime import date
import hashlib
from pathlib import Path
import re

from .viewer_markdown import markdown_text
from .viewer_history import DecisionHistory
from .wiki_reader import _open_page, _plain, _project, _snapshot, _targets


PAGE_SIZE = 6
_EXCERPT = 180


def _body(source, pages, targets):
    mentions = []
    content = _project(source, pages, targets, browse=True, mentions=mentions).content
    return _plain(markdown_text(content, title=source.reference["title"], mentions=mentions))


def _match_rank(term, source, pages, targets) -> int | None:
    """Order exact titles, title substrings and projected body matches."""
    if not term:
        return 1
    title = _plain(source.reference["title"]).casefold()
    if term == title:
        return 0
    if term in title:
        return 1
    if term in _body(source, pages, targets).casefold():
        return 2
    return None


def _periods(created: str) -> tuple[str, ...]:
    # The reader already chose the displayed date, including filename fallback.
    if created:
        try:
            date.fromisoformat(created)
        except ValueError:
            pass
        else:
            return "", created[:4], created[:7]
    return "", "undated"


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

    def search(self, query: str = "", scope: str = "", kind: str = "", page: int = 1, *,
               folder: tuple[str, ...] = (), period: str = "", browse: bool = False) -> dict:
        """Filter a wiki subtree and creation period, optionally counting alternatives."""
        if scope != "" and scope not in self.scopes:
            raise ValueError("invalid_scope")
        if type(page) is not int or page < 1:
            raise ValueError("invalid_page")
        if not isinstance(query, str) or not isinstance(kind, str) or type(browse) is not bool:
            raise ValueError("invalid_search")
        if not isinstance(folder, tuple) or any(
                not isinstance(part, str) or part in {"", ".", ".."} or not part.isprintable()
                or "/" in part or "\\" in part for part in folder):
            raise ValueError("invalid_folder")
        if not isinstance(period, str) or (period not in {"", "undated"}
                and not re.fullmatch(r"(?!0000)[0-9]{4}(?:-(?:0[1-9]|1[0-2]))?", period)):
            raise ValueError("invalid_period")
        term = _plain(query).casefold()
        with _snapshot(self.root, self.scopes) as pages:
            targets = _targets(pages, browse=True)
            # Each bucket retains the snapshot's path order. A blank search
            # needs body projection only for the six snippets on this page.
            kinds = set()
            folders, periods = {(): 0}, {"": 0}
            buckets = ([], [], [])
            for path, source in pages.items():
                ref = source.reference
                kinds.add(ref["page_type"])
                parts = tuple(path.split("/")[1:-1]) if browse or folder else ()
                dates = _periods(ref["created"]) if browse or period else ("",)
                in_folder = parts[:len(folder)] == folder
                in_period = period in dates
                rank = None
                relevant = (in_folder or in_period) if browse else (in_folder and in_period)
                if (relevant and (not scope or source.scope == scope)
                        and (not kind or ref["page_type"] == kind)):
                    rank = _match_rank(term, source, pages, targets)

                if browse:
                    # Keep zero counts for eligible branches. Each count reflects
                    # changing only that filter, preserving the other selections.
                    folder_hit = int(rank is not None and in_period)
                    period_hit = int(rank is not None and in_folder)
                    for depth in range(len(parts) + 1):
                        prefix = parts[:depth]
                        folders[prefix] = folders.get(prefix, 0) + folder_hit
                    for key in dates:
                        periods[key] = periods.get(key, 0) + period_hit
                if rank is not None and in_folder and in_period:
                    buckets[rank].append(path)

            matches = buckets[0] + buckets[1] + buckets[2]
            total = len(matches)
            count = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
            page = min(page, count)
            start = (page - 1) * PAGE_SIZE
            items = []
            history = DecisionHistory(pages) if browse and any(
                pages[key].decision for key in matches[start:start + PAGE_SIZE]) else None
            for path in matches[start:start + PAGE_SIZE]:
                source = pages[path]
                snippet = _snippet(_body(source, pages, targets), term)
                items.append({**source.reference, "scope": source.scope, "snippet": snippet})
                if history and source.decision:
                    info = history.describe(path)
                    items[-1].update(decision_status=info["status"], revision=info["revision"])
            result = {
                "total": total, "items": items,
                "page": page, "pages": count, "types": sorted(kinds),
                "revision": hashlib.sha256("\0".join(matches).encode()).hexdigest(),
            }
            if browse:
                result.update(folders=folders, periods=periods)
            return result

    def open_page(self, path: str, *, expected_content_sha256: str, as_of="", expected_revision="") -> dict:
        return _open_page(self.root, self.scopes, path, expected_content_sha256, browse=True,
                          as_of=as_of, expected_revision=expected_revision)

    def refresh(self, path):
        """Re-pin a changed citation only if the page is still eligible."""
        with _snapshot(self.root, self.scopes) as pages:
            if path not in pages:
                raise ValueError("page_unavailable")
            page = pages[path]
            version = DecisionHistory(pages).describe(path)["revision"] if page.decision else ""
            return page.reference["content_sha256"], version
