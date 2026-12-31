"""Read existing local evidence without opening a Vault or migrating SQLite."""

from collections import deque
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat

from .backup_export import _directory, _fingerprint, _regular_file, _unchanged
from .metrics import CURRENT_RELEASE_WINDOW_SECONDS, METRICS_LOG_REL, ROLLING_WINDOW_SIZE
from .release_identity import diagnostic_release_id
from .release_metrics import build_current_release_summary, current_release_timestamp
from .slo_policy import evaluate_metrics, load_policy
from .vault_refresh import RetrievalPageRefresher
from .vault_support import RETRIEVAL_CHUNK_ID_VERSION, RETRIEVAL_DB_REL, RETRIEVAL_POLICY_VERSION


MAX_DATABASE_BYTES = 256 * 1024 * 1024
MAX_EVENT_BYTES = 1024 * 1024
MAX_METRICS_BYTES = 16 * 1024 * 1024


def _wiki_fingerprint(root):
    hashes = {}

    def visit(path):
        with _directory(root / path) as directory:
            before = _fingerprint(os.fstat(directory))
            for name in os.listdir(directory):
                info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                child = path / name
                if stat.S_ISLNK(info.st_mode):
                    raise ValueError("unsafe wiki entry")
                if stat.S_ISDIR(info.st_mode):
                    visit(child)
                elif name.endswith(".md"):
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise ValueError("unsafe wiki page")
                    with _regular_file(directory, name) as page:
                        hashes[child.as_posix()] = hashlib.file_digest(page, "sha256").hexdigest()
                        _unchanged(page, directory, name, _fingerprint(info))
            if before != _fingerprint(os.fstat(directory)):
                raise ValueError("wiki changed")

    visit(Path("wiki"))
    return RetrievalPageRefresher.fingerprint(hashes)


def _check_sidecars(directory, name):
    for suffix in ("-journal", "-wal", "-shm"):
        try:
            os.stat(name + suffix, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise ValueError("database may be changing")


def _read_index(root):
    path = root / RETRIEVAL_DB_REL
    with _directory(path.parent) as directory:
        _check_sidecars(directory, path.name)
        with _regular_file(directory, path.name) as handle:
            info = os.fstat(handle.fileno())
            if info.st_nlink != 1 or not 100 <= info.st_size <= MAX_DATABASE_BYTES:
                raise ValueError("unsupported database")
            raw = handle.read(info.st_size + 1)
            _unchanged(handle, directory, path.name, _fingerprint(info))
            _check_sidecars(directory, path.name)
            if (len(raw) != info.st_size or raw[:16] != b"SQLite format 3\0"
                    or raw[18:20] != b"\1\1"):
                raise ValueError("incomplete or WAL database")
            return raw


def _queue(db, lineage):
    params = (lineage.provider, lineage.space_id, lineage.model, lineage.dimensions)
    matched = db.execute("""
        SELECT count(*) FROM chunk_embeddings e JOIN chunks c ON c.chunk_id = e.chunk_id
        WHERE e.provider = ? AND e.space_id = ? AND e.model = ? AND e.dimensions = ?
        AND e.content_hash = c.embedding_hash
    """, params).fetchone()[0]
    queue = {"recent": []}
    rows = db.execute("""
        SELECT status, count(*), max(updated_at), min(next_attempt_at), max(id)
        FROM embedding_jobs
        WHERE provider = ? AND space_id = ? AND model = ? AND dimensions = ?
        GROUP BY status ORDER BY max(id) DESC
    """, params)
    for status, count, updated, due, _ in rows:
        if status == "superseded":
            continue
        if status not in {"queued", "running", "retry_wait", "failed", "done"}:
            raise ValueError("unknown job state")
        queue.setdefault("latest", status)
        queue[status] = count
        if status == "retry_wait":
            queue["next_attempt_at"] = due if isinstance(due, str) else ""
        if status in {"queued", "running"} and isinstance(updated, str):
            queue["recent"].append({"status": status, "updated_at": updated})
    return matched, queue


def index_snapshot(root, lineage):
    # Work only on a bounded private copy. Even opening a WAL database in
    # read-only mode on disk can create shared-memory sidecars.
    try:
        raw = _read_index(root)
    except FileNotFoundError:
        return "missing", {}, {}
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(raw)
        del raw
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA query_only=ON")
        metadata = dict(db.execute("""
            SELECT key, value FROM index_metadata WHERE key IN (
                'refresh_state', 'chunk_identity_version', 'retrieval_policy_version', 'wiki_fingerprint')
        """))
        counts = {
            "documents": db.execute("SELECT count(*) FROM documents").fetchone()[0],
            "chunks": db.execute("SELECT count(*) FROM chunks").fetchone()[0],
        }
        queue = {}
        if lineage:
            matched, queue = _queue(db, lineage)
            counts["pending_embeddings"] = max(counts["chunks"] - matched, 0)
            for state in ("queued", "running", "retry_wait", "failed"):
                counts[state] = queue.get(state, 0)
        fresh = (
            metadata.get("refresh_state") == "ready"
            and metadata.get("chunk_identity_version") == RETRIEVAL_CHUNK_ID_VERSION
            and metadata.get("retrieval_policy_version") == RETRIEVAL_POLICY_VERSION
            and metadata.get("wiki_fingerprint") == _wiki_fingerprint(root)
        )
        return "fresh" if fresh else "stale", counts, queue


def slo_status(root):
    """Score only the current release's bounded sample windows, with no history export."""
    path = root / METRICS_LOG_REL
    now = datetime.now(timezone.utc)
    start = now - timedelta(seconds=CURRENT_RELEASE_WINDOW_SECONDS)
    release = diagnostic_release_id()
    capture = deque(maxlen=ROLLING_WINDOW_SIZE)
    modes = {key: deque(maxlen=ROLLING_WINDOW_SIZE) for key in ("fast", "balanced")}
    try:
        with _directory(path.parent) as directory, _regular_file(directory, path.name) as handle:
            info = os.fstat(handle.fileno())
            if info.st_nlink != 1:
                raise ValueError("unexpected metrics file")
            covered = info.st_size <= MAX_METRICS_BYTES
            if not covered:
                # Skip an incomplete first record in the bounded suffix. Only
                # score a truncated journal if it reaches back to the window start.
                handle.seek(info.st_size - MAX_METRICS_BYTES - 1)
                if handle.read(1) != b"\n":
                    handle.readline(MAX_EVENT_BYTES + 1)
            remaining = info.st_size - handle.tell()
            while remaining:
                line = handle.readline(min(remaining, MAX_EVENT_BYTES + 1))
                if not line or len(line) > MAX_EVENT_BYTES:
                    raise ValueError("unavailable metrics record")
                remaining -= len(line)
                record = json.loads(line)
                if not isinstance(record, dict):
                    continue
                if not covered:
                    stamp = record.get("ts") or record.get("timestamp_utc")
                    if isinstance(stamp, str):
                        when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                        covered = when.tzinfo is not None and when < start
                if record.get("event") != "tool_call":
                    continue
                ts = current_release_timestamp(record, release, start, now)
                if ts is None:
                    continue
                # Keep the same sample windows as the service, without retaining
                # arbitrary event fields, strings, timestamps or provider details.
                sample = {"duration_ms": int(record.get("duration_ms") or 0)}
                if record.get("tool") == "capture_memory":
                    sample["ok"] = record.get("ok") is True
                    sample["outcome"] = str(record.get("outcome") or "")[:64]
                    if "source_not_committed" in str(record.get("degraded_reasons")):
                        sample["degraded_reasons"] = "source_not_committed"
                    capture.append((sample, ts))
                elif record.get("tool") == "recall_context" and record.get("mode") in modes:
                    sample["degraded"] = bool(record.get("degraded"))
                    modes[record["mode"]].append((sample, ts))
    except FileNotFoundError:
        return "insufficient_data"
    if not covered:
        return "unknown"
    summary = build_current_release_summary(release, {"capture_memory": capture}, modes, start, now)
    return evaluate_metrics(load_policy(), summary)["status"]
