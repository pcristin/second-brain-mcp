"""Decision history over one eligible viewer snapshot. No filesystem lookups."""

from collections import defaultdict
from datetime import date, datetime, time, timezone
import hashlib
import re

from .temporal_selection import (
    MAX_TEMPORAL_CHAIN_NODES, frontmatter_path_list, parse_temporal_timestamp, select_current,
)


def check_date(value):
    if value == "":
        return
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            date.fromisoformat(value)
            return
        except ValueError:
            pass
    raise ValueError("invalid_date")


def decision_fields(text, meta, zone):
    # These are internal edges, never part of a page reference or a diagnostic.
    return {
        "trust_zone": zone,
        "valid_from": meta.get("valid_from", ""),
        "valid_until": meta.get("valid_until", ""),
        "supersedes": frontmatter_path_list(text, "supersedes"),
        "superseded_by": frontmatter_path_list(text, "superseded_by"),
    }


def _format(value):
    if value is None:
        return ""
    if value.time() == time.min:
        return value.date().isoformat()
    return value.isoformat().replace("+00:00", "Z")


class DecisionHistory:
    def __init__(self, pages):
        self.pages = pages
        self.now = datetime.now(timezone.utc)
        self.before, self.after = defaultdict(set), defaultdict(set)
        active = {path: page.scope for path, page in pages.items()
                  if page.decision and page.reference["status"] == "active"}
        for path, scope in active.items():
            fields = pages[path].decision
            for old in fields["supersedes"]:
                if active.get(old) == scope:
                    self.after[old].add(path)
                    self.before[path].add(old)
            for new in fields["superseded_by"]:
                if active.get(new) == scope:
                    self.after[path].add(new)
                    self.before[new].add(path)

    def _component(self, path):
        found = set()
        pending = {path}
        while pending:
            key = pending.pop()
            found.add(key)
            pending.update((self.before[key] | self.after[key]) - found)
            if len(found) + len(pending) > MAX_TEMPORAL_CHAIN_NODES:
                return []
        return sorted(found)

    def describe(self, path, as_of=""):
        check_date(as_of)
        keys = self._component(path)
        page = self.pages[path]
        version = hashlib.sha256()
        for key in keys:
            version.update(key.encode() + b"\0" + self.pages[key].reference["content_sha256"].encode())
        history = dict(revision=version.hexdigest(), status=page.reference["status"], as_of=as_of,
                       valid_from="", valid_until="", problem="", choice=None, previous=None, next=None)
        if not keys:
            return dict(history, problem="limit", status="uncertain")
        records, starts, ends = [], {}, {}
        # Always preserve the cited file's own bounds, even when it is
        # inactive or a neighbor prevents a unique choice.
        for key in [path, *(other for other in keys if other != path)]:
            fields = self.pages[key].decision
            try:
                start = starts[key] = parse_temporal_timestamp(fields["valid_from"], field="valid_from")
                end = ends[key] = parse_temporal_timestamp(fields["valid_until"], field="valid_until")
            except (ValueError, OverflowError):
                return dict(history, problem="invalid", status="uncertain")
            if start and end and end <= start:
                return dict(history, problem="invalid", status="uncertain")
            if key == path:
                history.update(valid_from=_format(start), valid_until=_format(end))
                if history["status"] != "active":
                    return dict(history, problem="inactive")
            records.append(dict(path=key, scope=page.scope, trust_zone=fields["trust_zone"], valid_from=start,
                                valid_until=end, superseded_by=sorted(self.after[key])))

        # Only this snapshot's same-scope decisions go into the shared temporal
        # selector. Its internal warnings may contain paths and stay private.
        # Scope was already matched exactly on every edge in this component.
        result = select_current(records, scope="", as_of=as_of or self.now.isoformat())
        if any(w.startswith("supersession_cycle:") for w in result["warnings"]):
            return dict(history, problem="cycle", status="uncertain")
        if any(len(self.after[k]) > 1 for k in keys):
            return dict(history, problem="ambiguous", status="uncertain")
        if any(w.startswith("supersession_boundary_mismatch:") for w in result["warnings"]):
            return dict(history, problem="mismatch", status="uncertain")

        def ref(key):
            return {**self.pages[key].reference, "revision": history["revision"], "as_of": as_of}

        for key in keys:
            if self.after[key]:
                successor, = self.after[key]
                ends[key] = ends[key] or starts[successor]
                if starts[key] and ends[key] and ends[key] <= starts[key]:
                    return dict(history, problem="invalid", status="uncertain")

        start, end = starts[path], ends[path]
        history["valid_until"] = _format(end)
        if len(self.before[path]) == 1:
            history["previous"] = ref(next(iter(self.before[path])))
        if self.after[path]:
            history["next"] = ref(next(iter(self.after[path])))
        if start and self.now < start:
            history["status"] = "future"
        elif end and self.now >= end:
            history["status"] = "superseded" if self.after[path] else "past"
        elif not start or self.after[path] and not end:
            history["status"] = "undated"
        else:
            history["status"] = "current"

        matches = result["current"]
        if any(not starts[item["path"]] for item in matches):
            history["problem"] = "missing"
        elif len(matches) > 1:
            history["problem"] = "ambiguous"
        elif not matches:
            history["problem"] = "gap"
        else:
            history["choice"] = ref(matches[0]["path"])
        return history
