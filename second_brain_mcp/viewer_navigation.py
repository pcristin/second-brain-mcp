"""Bounded, session-private history for ordinary GET links and browser Back."""
from collections import OrderedDict
from dataclasses import dataclass, replace
import secrets
from threading import Lock

from .memory_capture import PAGE_TYPES
from .viewer_browse import browse_page, recovery, results
from .viewer_history import check_date


@dataclass
class _Results:
    query: str = ""
    scope: str = ""
    kind: str = ""
    page: int = 1
    revision: str = ""
    focus: str = ""
    list_id: str = ""
    folder: tuple[str, ...] = ()
    period: str = ""
    offset: int | None = None


@dataclass(frozen=True)
class _Pin:
    path: str
    digest: str
    origin: _Results
    revision: str = ""
    as_of: str = ""


class Navigation:
    """Store filters and pins only. Each render reads a fresh eligible snapshot."""

    def __init__(self, index, base):
        self.index = index
        self.base = base
        self._lock = Lock()
        self._start = _Results()
        self._views = OrderedDict()
        self._destinations = OrderedDict()
        self._pins = OrderedDict()
        self._visited = OrderedDict()

    def _url(self, key):
        return self.base + ("?v=" + key if key else "")

    def _remember(self, cache, value, limit):
        key = secrets.token_hex(16)
        cache[key] = value
        while len(cache) > limit:
            cache.popitem(last=False)
        return self._url(key)

    def _origin(self, key):
        if not key:
            return self._start
        view = self._views.get(key) or self._destinations.get(key)
        if view is None:
            raise ValueError("expired_view")
        return view

    def search(self, query, scope, kind, view=""):
        if (len(query) > 160 or any(ord(c) < 32 for c in query) or (scope and scope not in self.index.scopes)
                or (kind and kind not in PAGE_TYPES)):
            raise ValueError("invalid_search")
        with self._lock:
            origin = self._origin(view)
            target = _Results(query.strip(), scope, kind, folder=origin.folder, period=origin.period)
            return self._remember(self._views, target, 128)

    def jump(self, view, page):
        if not page.isascii() or not page.isdecimal() or len(page) > 9 or int(page) < 1:
            raise ValueError("invalid_page")
        with self._lock:
            target = replace(self._origin(view), page=int(page), focus="", list_id="")
            return self._remember(self._views, target, 128)

    def check_decision(self, view, as_of):
        check_date(as_of)
        with self._lock:
            pin = self._visited.get(view)
            if not pin or not pin.revision:
                raise ValueError("expired_view")
            return self._remember(self._pins, replace(pin, as_of=as_of), 4096)

    def render(self, key):
        with self._lock:
            # Keep the pages actually opened separate from the much larger
            # set of possible destinations on each page.
            pin = self._visited.pop(key, None) or self._pins.pop(key, None)
            if pin:
                self._visited[key] = pin
                if len(self._visited) > 128:
                    self._visited.popitem(last=False)
                view = pin.origin
            elif key:
                view = self._views.pop(key, None) or self._destinations.pop(key, None)
                if view is None:
                    return 404, recovery(self.base, "View expired", "Start a new search to find this page.")
                self._views[key] = view
                if len(self._views) > 128:
                    self._views.popitem(last=False)
            else:
                view = self._start

            issued = 0

            def link(ref):
                nonlocal issued
                issued += 1
                origin = view if pin else replace(view, focus=ref["path"])
                target = _Pin(ref["path"], ref["content_sha256"], origin,
                              ref.get("revision", ""), ref.get("as_of", ""))
                # A single page can have thousands of backlinks. Its first
                # target must still work when its final one has been emitted.
                return self._remember(self._pins, target, max(4096, issued))

            if pin:
                back = self._remember(self._views, replace(view), 128)
                return self._open(pin, link, back, key)
            return self._results(view, link, key)

    def _open(self, pin, link, back, key):
        try:
            page = self.index.open_page(pin.path, expected_content_sha256=pin.digest,
                                        as_of=pin.as_of, expected_revision=pin.revision)
        except ValueError as exc:
            if str(exc) == "source_changed":
                try:
                    digest, revision = self.index.refresh(pin.path)
                except ValueError:
                    pass
                else:
                    fresh = replace(pin, digest=digest, revision=revision)
                    refresh = self._remember(self._pins, fresh, 4096)
                    return 409, recovery(self.base, "Page changed",
                                         "The file or its decision history changed. Check the new citation "
                                         "before using it.", back, refresh)
            return 404, recovery(self.base, "Page unavailable",
                                 "This page is no longer available in this view.", back)
        if history := page.get("decision"):
            self._visited[key] = replace(pin, revision=history["revision"])
        return 200, browse_page(self.base, page, back, link, key)

    def _results(self, view, link, key):
        try:
            found = self.index.search(view.query, view.scope, view.kind, view.page,
                                      folder=view.folder, period=view.period, browse=True)
        except ValueError:
            return 409, recovery(self.base, "Wiki unavailable", "Check the wiki and try your search again.")

        # Never reconstruct a breadcrumb from stale session metadata.
        if view.folder not in found["folders"] or view.period not in found["periods"]:
            return 404, recovery(self.base, "Selection unavailable", "Choose a folder or date again.")

        # Do not advance a cursor through a reordered or shortened list.
        changed = view.revision and view.revision != found["revision"]
        if changed and view.page > 1:
            first = replace(view, page=1, focus="", revision="")
            url = self._remember(self._views, first, 128)
            return 409, recovery(self.base, "Results changed",
                                 "The matching pages changed. Start on the first page to see the new list.", url)
        if changed or not view.list_id:
            view.list_id = secrets.token_hex(12)
        view.revision = found["revision"]
        if view.focus and not any(row["path"] == view.focus for row in found["items"]):
            view.focus = ""

        issued = 0

        def target(**changes):
            nonlocal issued
            issued += 1
            if "page" in changes:
                new = replace(view, focus="", list_id="", **changes)
            else:
                new = replace(view, page=1, focus="", list_id="", revision="", offset=None)
                new = replace(new, **changes)
            return self._remember(self._destinations, new, max(4096, issued))

        return 200, results(self.base, self.index.scopes, view, found, link, target, key)
