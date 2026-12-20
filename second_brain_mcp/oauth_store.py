"""Private, bounded persistence for owner-approved OAuth grants."""

import json
import os
from pathlib import Path
import sqlite3
import stat
import time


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

    def transaction(self):
        return _Transaction(self.path)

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
        db.execute("DELETE FROM records WHERE expires<=?", (time.time(),))
        count = db.execute("SELECT COUNT(*) FROM records WHERE kind=?", (kind,)).fetchone()[0]
        if count >= limit:
            raise ValueError("OAuth request capacity reached")
