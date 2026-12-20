"""Private, bounded persistence for owner-approved OAuth grants."""

import json
import logging
import os
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
import sqlite3
import stat
import time


class GrantEvent(StrEnum):
    ISSUED = "issued"
    ROTATED = "rotated"
    REFRESH_REUSE = "refresh_reuse"
    REFRESH_CONFLICT = "refresh_conflict"
    CLIENT_REVOKED = "client_revoked"
    CLIENT_REVOKED_SPENT = "client_revoked_spent"
    OWNER_REVOKED_ALL = "owner_revoked_all"
    EXPIRED_REFRESH_PURGED = "expired_refresh_purged"


def record_grant_event(db, event: GrantEvent):
    """Commit only a timestamp and an allowlisted transition alongside the grant."""
    db.execute("SAVEPOINT grant_history")
    try:
        db.execute("INSERT INTO grant_events(at,event) VALUES (?,?)", (int(time.time()), event.value))
        db.execute("DELETE FROM grant_events WHERE seq <= "
                   "(SELECT seq FROM grant_events ORDER BY seq DESC LIMIT 1 OFFSET 256)")
    except sqlite3.Error:
        # A failed diagnostic must not undo a revocation. If SQLite rolled
        # back the grant itself, abort rather than issue uncommitted tokens.
        if not db.in_transaction:
            raise
        db.execute("ROLLBACK TO grant_history")
        logging.getLogger(__name__).warning("oauth_grant_event_unavailable")
    db.execute("RELEASE grant_history")


class _Transaction:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        self.db = sqlite3.connect(self.path, timeout=5)
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.execute("BEGIN IMMEDIATE")
        return self.db

    def __exit__(self, exc_type, exc, traceback):
        try:
            if exc_type is None:
                self.db.commit()
            else:
                self.db.rollback()
        finally:
            self.db.close()


class OAuthStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        parent = path.parent.stat()
        if parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) != 0o700:
            raise ValueError("OAuth state directory must be owner-only (0700)")
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("OAuth state file must be owner-only (0600)")
        finally:
            os.close(fd)
        with self.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS records ("
                       "kind TEXT, key TEXT, payload TEXT, expires REAL, family TEXT, "
                       "PRIMARY KEY(kind, key))")
            db.execute("CREATE TABLE IF NOT EXISTS enrollment ("
                       "id INTEGER PRIMARY KEY CHECK(id=1), open_until REAL NOT NULL)")
            db.execute("INSERT OR IGNORE INTO enrollment VALUES (1, 0)")
            db.execute("CREATE TABLE IF NOT EXISTS grant_events ("
                       "seq INTEGER PRIMARY KEY, at INTEGER NOT NULL, event TEXT NOT NULL)")

    def transaction(self):
        return _Transaction(self.path)

    def status(self):
        """Local operator view. Never export identifiers, request data or credentials."""
        with self.transaction() as db:
            now = time.time()
            opened = db.execute("SELECT open_until>? FROM enrollment WHERE id=1", (now,)).fetchone()[0]
            valid, expired, unavailable = db.execute("""
                SELECT count(c.key), count(*) FILTER (WHERE r.expires<=:now),
                       count(*) FILTER (WHERE r.expires>:now AND c.key IS NULL)
                FROM records r LEFT JOIN records c
                  ON r.expires>:now AND c.kind='client' AND c.expires>:now
                  AND c.key=json_extract(r.payload,'$.client_id')
                  AND (coalesce(json_extract(c.payload,'$.client_secret_expires_at'),0)=0
                       OR json_extract(c.payload,'$.client_secret_expires_at')>:now)
                WHERE r.kind='refresh'
            """, {"now": now}).fetchone()
            history = [
                {"at": datetime.fromtimestamp(at, timezone.utc).isoformat(), "event": GrantEvent(reason).value}
                for at, reason in db.execute("SELECT at,event FROM grant_events ORDER BY seq")
            ]
        return {"enrollment_open": bool(opened), "renewable_grants": valid,
                "expired_refreshes": expired, "grants_with_unavailable_clients": unavailable,
                "events": history}

    @staticmethod
    def put(db, kind, key, payload, expires, family=""):
        db.execute("INSERT OR REPLACE INTO records VALUES (?, ?, ?, ?, ?)",
                   (kind, key, json.dumps(payload), expires, family))

    @staticmethod
    def get(db, kind, key):
        row = db.execute("SELECT payload FROM records WHERE kind=? AND key=? AND expires>?",
                         (kind, key, time.time())).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def consume(db, kind, key):
        row = db.execute("DELETE FROM records WHERE kind=? AND key=? AND expires>? "
                         "RETURNING payload", (kind, key, time.time())).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def reserve(db, kind, limit):
        now = time.time()
        removed = db.execute("DELETE FROM records WHERE kind='refresh' AND expires<=?", (now,))
        if removed.rowcount:
            record_grant_event(db, GrantEvent.EXPIRED_REFRESH_PURGED)
        db.execute("DELETE FROM records WHERE expires<=?", (now,))
        count = db.execute("SELECT COUNT(*) FROM records WHERE kind=?", (kind,)).fetchone()[0]
        if count >= limit:
            raise ValueError("OAuth request capacity reached")
