"""Private, filtered snapshot handling for recall profiling."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat

from second_brain_mcp.runtime_config import vault_root

PRODUCTION_ROOT = vault_root().resolve()
PROFILE_CACHE = Path(".second-brain-cache")
PROFILE_DATABASES = ("retrieval.sqlite3", "embeddings.sqlite3")
PROFILE_FIXTURE = Path("wiki/projects/recall-profile-fixture.md")
PROFILE_MARKER = ".profile-snapshot"
SECRET_PATTERN = re.compile(
    rb"(?i)(?:sk-[a-z0-9]{20,}|gh[pousr]_[a-z0-9_]{30,}|"
    rb"AKIA[0-9A-Z]{16}|-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----)"
)


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def validate_snapshot_root(root: Path) -> Path:
    """Validate that root is a private snapshot, never a production path."""
    resolved = root.expanduser().resolve()
    if resolved == PRODUCTION_ROOT or _is_within(resolved, PRODUCTION_ROOT):
        raise ValueError("profiling requires a private snapshot, not the production root")
    if not resolved.is_dir() or not (resolved / "wiki").is_dir():
        raise ValueError("profiling requires a private snapshot containing wiki pages")
    if not (resolved / PROFILE_MARKER).is_file():
        raise ValueError("profiling requires a filtered private snapshot")
    if stat.S_IMODE(resolved.stat().st_mode) & 0o077:
        raise ValueError("snapshot permissions must be private (mode 700 or stricter)")
    forbidden = (
        ".git",
        "raw",
        "backups",
        ".env",
        ".env.local",
        ".second-brain-cache/metrics.jsonl",
        ".second-brain-cache/audit.jsonl",
    )
    if any((resolved / name).exists() for name in forbidden):
        raise ValueError("snapshot includes an excluded operational or credential path")
    return resolved


def _screen_database(path: Path) -> None:
    if not path.exists():
        return
    uri_path = path.as_posix().replace("?", "%3f")
    connection = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True)
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if "chunks" not in tables:
            return
        for (value,) in connection.execute("SELECT text FROM chunks"):
            if isinstance(value, str):
                data = value.encode("utf-8", errors="ignore")
            elif isinstance(value, bytes):
                data = value
            else:
                continue
            if SECRET_PATTERN.search(data):
                raise ValueError("snapshot credential screening rejected derived text")
    finally:
        connection.close()


def _copy_sqlite_read_only(source: Path, destination: Path) -> None:
    source_uri = source.as_posix().replace("?", "%3f")
    source_connection = sqlite3.connect(f"file:{source_uri}?mode=ro", uri=True)
    destination_connection = sqlite3.connect(destination)
    try:
        source_connection.execute("PRAGMA query_only=ON")
        source_connection.backup(destination_connection)
    finally:
        destination_connection.close()
        source_connection.close()
    os.chmod(destination, 0o600)


def safe_snapshot_copy(source: Path, destination: Path) -> Path:
    """Copy canonical Markdown and required derived databases only.

    The source is opened read-only. Git data, raw/private content, config,
    backups, metrics, audits, logs, and other files are never copied.
    """
    source = source.expanduser().resolve()
    destination = destination.expanduser().resolve()
    if not source.is_dir() or not (source / "wiki").is_dir():
        raise ValueError("snapshot source must contain wiki pages")
    if source == destination or _is_within(destination, source):
        raise ValueError("snapshot destination must be outside its source")
    if destination.exists():
        raise ValueError("snapshot destination already exists")
    destination.mkdir(parents=True, mode=0o700)
    os.chmod(destination, 0o700)
    try:
        wiki_destination = destination / "wiki"
        for source_page in sorted((source / "wiki").rglob("*.md")):
            if source_page.is_symlink() or not source_page.is_file():
                continue
            content = source_page.read_bytes()
            if SECRET_PATTERN.search(content):
                raise ValueError("snapshot credential screening rejected canonical text")
            target = wiki_destination / source_page.relative_to(source / "wiki")
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            target.write_bytes(content)
            os.chmod(target, 0o600)

        source_cache = source / PROFILE_CACHE
        for database_name in PROFILE_DATABASES:
            source_database = source_cache / database_name
            if not source_database.is_file():
                continue
            _screen_database(source_database)
            target_database = destination / PROFILE_CACHE / database_name
            target_database.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            _copy_sqlite_read_only(source_database, target_database)

        marker = destination / PROFILE_MARKER
        marker.write_text("filtered-profile-snapshot-v1\n", encoding="utf-8")
        os.chmod(marker, 0o600)
        for directory in sorted(
            (path for path in destination.rglob("*") if path.is_dir()),
            key=lambda item: len(item.parts),
            reverse=True,
        ):
            os.chmod(directory, 0o700)
        os.chmod(destination, 0o700)
        return destination
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise
