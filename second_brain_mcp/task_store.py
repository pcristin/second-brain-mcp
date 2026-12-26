"""Private, append-only task revisions. No changes to canonical Markdown or Git."""

import hashlib
import json
import os
import sqlite3
import stat
import tempfile
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .project_writes import ProjectWriteDenied

DB_REL = ".second-brain-state/tasks.sqlite3"
_SCHEMA = """
CREATE TABLE task_events (
    operation_digest TEXT PRIMARY KEY NOT NULL, request_digest TEXT NOT NULL,
    task_id TEXT NOT NULL, version INTEGER NOT NULL CHECK(version > 0),
    action TEXT NOT NULL CHECK(action IN ('create', 'track', 'edit', 'complete', 'reopen', 'cancel')),
    basis TEXT NOT NULL CHECK(basis IN ('user_request', 'verified_completion')),
    updated_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('open', 'done', 'cancelled')),
    origin TEXT NOT NULL CHECK(origin IN ('note', 'standalone', 'attached')),
    source_key TEXT NOT NULL, scope TEXT NOT NULL, list_name TEXT NOT NULL,
    text TEXT, due TEXT,
    CHECK((origin = 'note' AND text IS NULL) OR (origin != 'note' AND text IS NOT NULL)),
    CHECK((origin = 'standalone') = (source_key = '')),
    UNIQUE(task_id, version)
)
"""


class TaskStoreUnavailable(RuntimeError):
    """Fail closed when reading task history, including for the open list."""


def digest(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def source_key(path, scope):
    return digest("page", path, scope or "global")


def line_id(key, text):
    return digest("line", key, text.strip())


def _path(root):
    path = Path(root).resolve() / DB_REL
    if path.parent.is_symlink() or (path.parent.exists() and not path.parent.is_dir()):
        raise TaskStoreUnavailable
    for suffix in ("", "-journal", "-wal", "-shm"):
        candidate = path.with_name(path.name + suffix)
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise TaskStoreUnavailable
    return path


def _initialize(path):
    """Publish a fully initialized file. Readers never see an empty SQLite database."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as work:
        fresh = Path(work) / "tasks.sqlite3"
        with closing(sqlite3.connect(fresh)) as db:
            fresh.chmod(0o600)
            db.execute(_SCHEMA)
        os.replace(fresh, path)
    for parent in (path.parent, path.parent.parent):
        fd = os.open(parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextmanager
def connection(root, *, write=False):
    """Writers already hold a wiki snapshot and then the vault mutation lock."""
    try:
        path = _path(root)
        if not path.exists():
            if not write:
                yield None
                return
            _initialize(path)
        mode = "rw" if write else "ro"
        with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            if write:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
            else:
                # Pin the first read through all projections, even if a writer is waiting.
                db.execute("BEGIN")
            with db:
                yield db
    except ProjectWriteDenied:
        raise
    except (sqlite3.Error, OSError) as exc:
        raise TaskStoreUnavailable from exc


def latest(db, task_id=""):
    if db is None:
        return {}
    query = """
        SELECT * FROM task_events AS e WHERE NOT EXISTS (
            SELECT 1 FROM task_events AS n WHERE n.task_id=e.task_id AND n.version>e.version
        )
    """
    if task_id:
        query += " AND e.task_id=?"
    from . import task_schedule

    items = {row["task_id"]: dict(row) for row in db.execute(query, (task_id,) if task_id else ())}
    task_schedule.hydrate(db, items.values())
    return items


def previous(db, op):
    row = db.execute("SELECT * FROM task_events WHERE operation_digest=?", (op,)).fetchone()
    if not row:
        return None
    from . import task_schedule

    state = dict(row)
    task_schedule.hydrate(db, [state])
    return state


def note_states_at(root, as_of):
    """Use the revision visible at briefing time. Never pass private task text to a verifier."""
    cutoff = datetime.fromisoformat(as_of).astimezone(UTC).isoformat(timespec="microseconds")
    with connection(root) as db:
        if db is None:
            return {}
        return {
            r[0]: r[1]
            for r in db.execute(
                """
            SELECT task_id, status FROM task_events AS e
            WHERE origin='note' AND updated_at<=? AND NOT EXISTS (
                SELECT 1 FROM task_events AS n
                WHERE n.task_id=e.task_id AND n.version>e.version AND n.updated_at<=?
            )
        """,
                (cutoff, cutoff),
            )
        }


def append(db, op, request, action, basis, state):
    row = dict(
        state,
        operation_digest=op,
        request_digest=request,
        action=action,
        basis=basis,
        updated_at=datetime.now(UTC).isoformat(timespec="microseconds"),
        version=state["version"] + 1,
    )
    db.execute(
        """
        INSERT INTO task_events (
            operation_digest, request_digest, task_id, version, action, basis, updated_at,
            status, origin, source_key, scope, list_name, text, due
        ) VALUES (
            :operation_digest, :request_digest, :task_id, :version, :action, :basis, :updated_at,
            :status, :origin, :source_key, :scope, :list_name, :text, :due
        )
    """,
        row,
    )
    from . import task_schedule

    task_schedule.persist(db, row)
    return row


def snapshot(root, destination):
    with connection(root) as db:
        if db is None:
            return False
        with closing(sqlite3.connect(destination)) as target:
            destination.chmod(0o600)
            db.backup(target)
    verify(destination)
    return True


def verify(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("invalid task history")
        db.execute("SELECT task_id, version, status FROM task_events LIMIT 1")
