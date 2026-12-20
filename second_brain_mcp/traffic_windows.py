"""Supplemental traffic views. Never combine releases to decide the live SLO."""

from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta
from hashlib import sha256
from math import ceil

TOOLS = ("fast", "balanced", "capture_memory", "save_memory", "answer_context")
REASONS = ("rerank_timeout", "rerank_budget_exhausted", "source_generation_changed")
MAX_PREFIX_EVENTS = 8000


def number(value):
    return value if type(value) is int and value >= 0 else 0


def fingerprint(value):
    return sha256(str(value or "").encode()).hexdigest()[:16]


def project(record):
    event = record.get("event")
    tool = record.get("tool")
    duration = number(record.get("duration_ms"))
    if event == "answer_provider":
        shadow = record.get("route") == "shadow"
        luna = record.get("luna_status") == "answered"
        jev = record.get("jev_status") == "answered"
        outcome = (
            "both"
            if jev and luna
            else "luna_only"
            if luna
            else "jev_only"
            if jev
            else "neither"
        )
        counters = {
            "count": 1,
            "luna_accepted": int(luna),
            "local_answer": int(record.get("status") == "local_answer"),
            "fallback": int(bool(record.get("fallback"))),
            "fallback_answered": int(bool(record.get("fallback") and jev)),
        }
        if shadow:
            counters["shadow_" + outcome] = 1
        for k in ("input_tokens", "output_tokens", "cached_tokens", "calls"):
            counters[k] = number(record.get(k))
        for k in ("long_note", "personal_goal", "local_review", "windowed"):
            counters[k] = int(record.get(k) is True)
        reason = record.get("reason")
        if reason in (
            "invalid_quote",
            "sensitive_request",
            "source_changed",
            "source_too_large",
            "source_excluded",
            "answer_rejected",
            "luna_unavailable",
            "conflict",
            "unknown",
            "invalid_response",
            "invalid_draft",
            "request_too_large",
            "protected_goal",
        ):
            counters[reason] = 1
        return "provider", duration, 0, counters
    if event != "tool_call":
        return
    if tool == "recall_context":
        tool = record.get("mode")
        if tool not in ("fast", "balanced"):
            return
    elif tool not in TOOLS[2:]:
        return
    counters = {"count": 1, "errors": int(record.get("ok") is False)}
    route = record.get("rerank_route")
    if tool == "balanced" and route in ("local", "local_then_provider", "provider"):
        counters[route] = 1
        if record.get("rerank_failure_code") == "deadline_exhausted":
            counters[route + "_timeout"] = 1
    if record.get("degraded"):
        counters["degraded"] = 1
        reasons = {
            r.strip()
            for r in str(record.get("degraded_reasons", ""))
            .replace(",", "|")
            .split("|")
        }
        for reason in REASONS:
            if reason in reasons:
                counters[reason] = 1
    return tool, duration, number(record.get("stage_rerank_ms")), counters


def p95(values):
    return sorted(values)[ceil(len(values) * 0.95) - 1] if values else None


class Window:
    def __init__(self, size):
        self.releases = set()
        self.data = defaultdict(Counter)
        self.latencies = defaultdict(lambda: deque(maxlen=size))
        self.rerank = deque(maxlen=size)

    def add(self, version, tool, duration, rerank, counts):
        self.releases.add(version)
        self.data[tool].update(counts)
        self.latencies[tool].append(duration)
        if tool == "balanced" and rerank:
            self.rerank.append(rerank)

    def report(self):
        view = {"release_count": len(self.releases)}
        for tool in (*TOOLS, "provider"):
            lat = self.latencies[tool]
            view[tool] = {
                "count": 0,
                **self.data[tool],
                "latency_samples": len(lat),
                "p95_ms": p95(lat),
            }
        view["balanced"].update(
            rerank_p95_ms=p95(self.rerank), rerank_samples=len(self.rerank)
        )
        return view


class TrafficWindows:
    """Re-evaluate compact, allow-listed prefix events when a cached scan ages."""

    def __init__(self, now, release, size, checkpoint):
        self.now = now.timestamp()
        self.release = fingerprint(release)
        self.windows = {
            key: ((now - timedelta(days=days)).timestamp(), Window(size))
            for key, days in (("release_24h", 1), ("all_7d", 7), ("all_30d", 30))
        }
        self.prefix = [] if checkpoint else None

    def observe(self, record):
        data = project(record)
        if not data:
            return
        try:
            raw = record.get("ts") or record.get("timestamp_utc")
            stamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                return
            ts = stamp.timestamp()
        except (OverflowError, OSError, ValueError):
            return
        self.add((ts, fingerprint(record.get("release_id")), *data))

    def add(self, row):
        ts, version, *metrics = row
        if not self.windows["all_30d"][0] <= ts <= self.now:
            return
        if self.prefix is not None:
            if len(self.prefix) >= MAX_PREFIX_EVENTS:
                self.prefix = None
            else:
                self.prefix.append(row)
        for key, (start, window) in self.windows.items():
            if ts >= start and (key != "release_24h" or version == self.release):
                window.add(version, *metrics)

    def summary(self):
        return {k: window.report() for k, (_, window) in self.windows.items()}
