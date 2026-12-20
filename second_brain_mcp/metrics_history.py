"""Reuse only the immutable, out-of-window prefix of a metrics journal."""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
from typing import BinaryIO


@dataclass
class HistoryCheckpoint:
    """Private, bounded JSON exchanged with one isolated reporting worker."""

    payload: bytes = b""


def _in_or_after_window(record: dict, start: datetime) -> bool:
    # Future samples can become current. Stop before the first possible live
    # event regardless of release, ordering, or whether it failed.
    raw = record.get("ts") or record.get("timestamp_utc")
    if not raw:
        return False
    try:
        timestamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return timestamp.tzinfo is not None and timestamp >= start
    except (ValueError, OverflowError):
        return False


def _lines(handle: BinaryIO, remaining: int):
    # A concurrent append belongs to the next report.
    while remaining > 0:
        line = handle.readline(remaining)
        if not line:
            break
        remaining -= len(line)
        yield line


class MetricHistory:
    """All-time totals and bounded rolling buffers, never live SLO samples."""

    def __init__(self, status: dict, recent_limit: int, window_size: int, traffic=None):
        def durations():
            return defaultdict(lambda: deque(maxlen=window_size))

        self.status = status
        self.traffic = traffic
        self.recent = deque(maxlen=recent_limit)
        self.tools = durations()
        self.modes = durations()
        self.stages = defaultdict(durations)

    def _restore(self, handle, size, start, payload, digest) -> bool:
        saved = json.loads(payload)
        remaining = saved["offset"]
        if (remaining > size or start < datetime.fromisoformat(saved["window_start"])
                or self.recent.maxlen != saved["recent_limit"]):
            return False
        # Inode, size and mtime cannot prove the old bytes survived a rewrite.
        while remaining:
            block = handle.read(min(remaining, 1024 * 1024))
            if not block:
                return False
            digest.update(block)
            remaining -= len(block)
        if digest.hexdigest() != saved["sha256"]:
            return False
        if self.traffic:
            if "traffic" not in saved:
                return False
            for row in saved["traffic"]:
                self.traffic.add(row)
        self.status.update(saved["status"])
        self.recent.extend(saved["recent"])
        for key, values in saved["tools"].items():
            self.tools[key].extend(values)
        for key, values in saved["modes"].items():
            self.modes[key].extend(values)
        for mode, stages in saved["stages"].items():
            for stage, values in stages.items():
                self.stages[mode][stage].extend(values)
        return True

    def _freeze(self, offset, start, digest, safe_record) -> bytes:
        if not offset or (self.traffic and self.traffic.prefix is None):
            return b""
        payload = json.dumps({
            "offset": offset, "sha256": digest.hexdigest(), "window_start": start.isoformat(),
            "status": self.status, "recent_limit": self.recent.maxlen,
            "traffic": self.traffic.prefix if self.traffic else [],
            "recent": [safe_record(item) for item in self.recent],
            "tools": self.tools, "modes": self.modes, "stages": self.stages,
        }, default=list, separators=(",", ":")).encode()
        return payload if len(payload) <= 1024 * 1024 else b""

    def records(self, path: Path, start: datetime, checkpoint: HistoryCheckpoint | None, safe_record):
        payload = b""
        if checkpoint is not None:
            payload, checkpoint.payload = checkpoint.payload, b""
        try:
            handle = path.open("rb")
        except FileNotFoundError:
            return
        with handle:
            size = os.fstat(handle.fileno()).st_size
            digest = hashlib.sha256()
            if payload and not self._restore(handle, size, start, payload, digest):
                handle.seek(0)
                digest = hashlib.sha256()
            offset = handle.tell()
            for line in _lines(handle, size - offset):
                try:
                    record = json.loads(line.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    record = None
                if checkpoint is not None:
                    # Even valid JSON without a newline might be extended.
                    if not line.endswith(b"\n") or (isinstance(record, dict)
                                                    and _in_or_after_window(record, start)):
                        checkpoint.payload = self._freeze(offset, start, digest, safe_record)
                        checkpoint = None
                    else:
                        digest.update(line)
                        offset += len(line)
                if isinstance(record, dict):
                    yield record
            if checkpoint is not None:
                checkpoint.payload = self._freeze(offset, start, digest, safe_record)
