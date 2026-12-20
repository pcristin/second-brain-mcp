#!/usr/bin/env python3
"""Create, verify, and restore Second Brain local backups."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from second_brain_mcp.runtime_config import vault_root

from second_brain_mcp.server import Vault
from second_brain_mcp import task_store
from second_brain_mcp.connector_events import load_envelope
from scripts.standard_backup_integrity import FORMAT_VERSION, check_archive, publish_restore


BACKUP_FORMAT_VERSION = FORMAT_VERSION
DEFAULT_SERVICE_UNIT = Path("/etc/systemd/system/second-brain-mcp.service")
ROOT_FILE_ALLOWLIST = (
    "AGENTS.md",
    "README.md",
    "purpose.md",
    "schema.md",
)
DIR_ALLOWLIST = (
    "reviews",
    "templates",
    "wiki",
)
REPLAY_EVIDENCE_DIR_ALLOWLIST = (
    "raw/events",
    "raw/quarantine/connector-events",
    "raw/memory-operations",
)
CACHE_FILE_ALLOWLIST = (
    ".second-brain-cache/retrieval.sqlite3",
)


def create_backup(
    root: Path,
    output_dir: Path,
    *,
    service_unit: Path | None = DEFAULT_SERVICE_UNIT,
    keep: int | None = None,
) -> Path:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError("backup source must be an existing vault directory")
    if keep is not None and keep < 1:
        raise ValueError("keep must be positive")
    archive = output_dir / f"second-brain-backup-{_utc_stamp()}.tar.gz"
    from second_brain_mcp.triage_store import TriageStore, DB_REL
    with tempfile.TemporaryDirectory() as snapshot_dir:
        entries = _backup_entries(root, service_unit=service_unit)
        # The retrieval worker can change the database while the archive is
        # compressed. Hash and write the same committed SQLite snapshot.
        for index, (rel, source) in enumerate(entries):
            if rel in CACHE_FILE_ALLOWLIST:
                frozen = Path(snapshot_dir) / "retrieval.sqlite3"
                with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as live, \
                        closing(sqlite3.connect(frozen)) as copy:
                    live.backup(copy)
                entries[index] = (rel, frozen)
        state_path = root / DB_REL
        if _contained_regular_file(root, state_path):
            store = TriageStore(root)
            snapshot = Path(snapshot_dir) / 'triage.sqlite3'
            store.snapshot(snapshot)
            entries.append((DB_REL, snapshot))
            # Use the snapshot for references as well, so the ledger and evidence agree.
            with closing(sqlite3.connect(snapshot)) as db:
                references = {item.get('raw_path', '') for item in (json.loads(row[0]) for row in db.execute('SELECT data FROM jobs')) if item.get('privacy', 'personal') in {'personal', 'public'} and item.get('reason') != 'sensitive_input'}
            existing_names = {name for name, _ in entries}
            for raw_path in sorted(references):
                try:
                    rel = _safe_member_path(raw_path)
                    if rel.parts[:2] != ('raw', 'sources') or rel.as_posix() != raw_path:
                        continue
                    source = root / rel
                    if not _contained_regular_file(root, source):
                        continue
                    text = source.read_bytes().decode('utf-8')
                    from second_brain_mcp.memory_capture import SENSITIVE_RE
                    if SENSITIVE_RE.search(text):
                        continue
                    if raw_path not in existing_names:
                        entries.append((raw_path, source))
                        existing_names.add(raw_path)
                except (ValueError, UnicodeError, OSError):
                    continue
        tasks = Path(snapshot_dir) / "tasks.sqlite3"
        if task_store.snapshot(root, tasks):
            entries.append((task_store.DB_REL, tasks))
        attributed = _attributed_entries(root,Path(snapshot_dir))
        replacements = {path for path,_ in attributed}
        entries = [(path,source) for path,source in entries if path not in replacements] + attributed
        manifest = _manifest(root, entries, service_unit=service_unit)
        # A service file or a surviving index can mask a missing wiki. Check
        # the actual snapshot before creating or replacing any archive.
        if not any(
            item["path"].startswith("wiki/") and item["path"].endswith(".md") and item["size"] > 0
            for item in manifest["files"]
        ):
            raise ValueError("backup source must contain a nonempty Markdown page under wiki/")
        output_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output_dir, prefix=".backup-") as work:
            pending = Path(work) / archive.name
            with tarfile.open(pending, 'w:gz') as tar:
                _add_bytes(tar, 'manifest.json', json.dumps(manifest, indent=2, sort_keys=True).encode('utf-8'))
                for rel_path, source in entries:
                    _add_file(tar, source, rel_path)
            pending.chmod(0o600)
            check_archive(pending)
            pending.replace(archive)
    if keep is not None:
        prune_backups(output_dir, keep=keep)
    return archive


def _registered_original(root, reference):
    """Read only a safe original exactly bound to its durable writer receipt."""
    from second_brain_mcp.attributed_capture_recall import _payload, MAX_DOCUMENT_BYTES
    from second_brain_mcp.source_connections import parse_raw_source
    rel = _safe_member_path(reference['path'])
    source = root/rel
    if (rel.parts[:2] != ('raw','sources') or not _contained_regular_file(root,source)
            or source.stat().st_size > MAX_DOCUMENT_BYTES):
        raise ValueError('registered_original_unavailable')
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != reference['content_sha256']:
        raise ValueError('registered_original_changed')
    document = parse_raw_source(rel.as_posix(),rel.as_posix(),raw)
    if document is None or document.content_sha256 != reference['payload_sha256']:
        raise ValueError('registered_payload_changed')
    _payload(document,rel.as_posix())  # Preserve personal/public and trust exclusions.
    return raw


def _attributed_entries(root, snapshot_dir):
    """Freeze ledger and registered originals together, including Git-ignored raw."""
    from second_brain_mcp.attributed_capture_store import DB_REL, snapshot_records
    registry = root/DB_REL
    # Let snapshot_records reject symlinks/corruption; never silently skip a ledger.
    if not registry.exists() and not registry.is_symlink() and not registry.parent.is_symlink():
        return []
    snapshot = snapshot_dir/'attributed-captures.sqlite3'
    vault = Vault(root)
    with vault._wiki_source_read_lock(), vault._mutation_lock():
        references = snapshot_records(root,snapshot)
        with closing(sqlite3.connect(snapshot)) as db:
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('invalid_attributed_registry')
        entries = [(DB_REL,snapshot)]
        for reference in references:
            raw = _registered_original(root,reference)
            destination = snapshot_dir/'originals'/reference['path']
            destination.parent.mkdir(parents=True,exist_ok=True)
            destination.write_bytes(raw)
            destination.chmod(0o600)
            entries.append((reference['path'],destination))
    return entries


def prune_backups(output_dir: Path, *, keep: int) -> list[Path]:
    if keep < 1:
        raise ValueError("keep must be positive")
    archives = sorted(
        output_dir.glob("second-brain-backup-*.tar.gz"),
        key=lambda path: (path.stat().st_mtime, path.name),
        reverse=True,
    )
    removed = []
    for archive in archives[keep:]:
        archive.unlink()
        removed.append(archive)
    return removed


def verify_backup(archive: Path, *, expect_query: str = "") -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as temp_name:
        restore_root = Path(temp_name) / "vault"
        receipt = restore_backup(archive, restore_root)
        counts = Vault(restore_root).rebuild_retrieval_index()
        results = Vault(restore_root).search_wiki(expect_query) if expect_query else []
        query_ok = bool(results) if expect_query else True
    return {
        "ok": query_ok,
        "format_version": BACKUP_FORMAT_VERSION,
        "verified_files": receipt["restored_files"],
        "documents": counts.get("documents", 0),
        "chunks": counts.get("chunks", 0),
        "expect_query": expect_query,
        "query_ok": query_ok,
    }


def restore_backup(archive: Path, target_root: Path, *, force: bool = False) -> dict[str, Any]:
    if target_root.is_symlink():
        raise ValueError("restore target cannot be a symlink")
    target_root = target_root.resolve()
    if target_root.exists() and not force:
        raise FileExistsError(f"restore target exists: {target_root}")
    if archive.resolve().is_relative_to(target_root):
        raise ValueError("restore would overwrite its source archive")
    target_root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target_root.parent, prefix=".restore-") as work:
        staged = Path(work) / "vault"
        staged.mkdir(mode=0o700)
        restored = check_archive(archive, staged)
        _check_restored_state(staged)
        previous = publish_restore(staged, target_root, force=force)
    receipt = {"ok": True, "target_root": str(target_root), "restored_files": restored}
    if previous is not None:
        receipt["previous_root"] = str(previous)
    return receipt


def _check_restored_state(target_root: Path) -> None:
    if (target_root / task_store.DB_REL).is_file():
        task_store.verify(target_root / task_store.DB_REL)
    if (target_root / '.second-brain-state/triage.sqlite3').is_file():
        from second_brain_mcp.triage_store import TriageStore
        with TriageStore(target_root).connection() as db:
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('invalid_triage_backup')
    from second_brain_mcp.attributed_capture_store import DB_REL as attributed_db
    if (target_root/attributed_db).exists():
        with closing(sqlite3.connect(target_root/attributed_db)) as db:
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('invalid_attributed_backup')
            references = db.execute('SELECT path,content_sha256,payload_sha256 FROM records').fetchall()
        for row in references:
            _registered_original(target_root,dict(zip(('path','content_sha256','payload_sha256'),row)))


def read_manifest(archive: Path) -> dict[str, Any]:
    with tarfile.open(archive, "r:gz") as tar:
        manifest_file = tar.extractfile("manifest.json")
        if manifest_file is None:
            raise ValueError("backup archive is missing manifest.json")
        return json.load(manifest_file)


def _backup_entries(root: Path, *, service_unit: Path | None) -> list[tuple[str, Path]]:
    entries: list[tuple[str, Path]] = []
    for rel in ROOT_FILE_ALLOWLIST:
        source = root / rel
        if _contained_regular_file(root, source):
            entries.append((rel, source))
    for rel_dir in (*DIR_ALLOWLIST, *REPLAY_EVIDENCE_DIR_ALLOWLIST):
        source_dir = root / rel_dir
        if not source_dir.is_dir():
            continue
        for source in sorted(source_dir.rglob("*")):
            if _contained_regular_file(root, source):
                entries.append((source.relative_to(root).as_posix(), source))
    for rel in CACHE_FILE_ALLOWLIST:
        source = root / rel
        if _contained_regular_file(root, source):
            entries.append((rel, source))
    entries.extend(_connector_body_entries(root))
    if service_unit is not None and service_unit.is_file():
        entries.append(("config/second-brain-mcp.service", service_unit))
    return entries


def _connector_body_entries(root: Path) -> list[tuple[str, Path]]:
    entries: dict[str, Path] = {}
    event_root = root / "raw" / "events"
    if not event_root.is_dir():
        return []
    for event_path in sorted(event_root.rglob("*.json")):
        try:
            envelope = load_envelope(event_path)
            raw_rel = _safe_member_path(envelope["raw_path"])
        except (KeyError, TypeError, ValueError):
            continue
        if raw_rel.parts[:2] not in {
            ("raw", "inbox"),
            ("raw", "sources"),
        }:
            continue
        source = root / raw_rel
        if _contained_regular_file(root, source):
            entries[raw_rel.as_posix()] = source
    return sorted(entries.items())


def _contained_regular_file(root: Path, source: Path) -> bool:
    try:
        relative = source.relative_to(root)
    except ValueError:
        return False
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            return False
    try:
        resolved = source.resolve(strict=True)
    except OSError:
        return False
    return resolved.is_file() and resolved.is_relative_to(root)


def _manifest(root: Path, entries: list[tuple[str, Path]], *, service_unit: Path | None) -> dict[str, Any]:
    files = []
    for rel_path, source in entries:
        files.append(
            {
                "path": rel_path,
                "sha256": _sha256(source),
                "size": source.stat().st_size,
            }
        )
    return {
        "format_version": BACKUP_FORMAT_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_root": str(root),
        "git_head": _git_head(root),
        "env_keys": _env_keys(root / ".env.local"),
        "service_unit_included": bool(service_unit is not None and service_unit.is_file()),
        "files": files,
    }


def _env_keys(path: Path) -> list[str]:
    if not path.is_file():
        return []
    keys = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        keys.append(stripped.split("=", 1)[0].strip())
    return sorted(dict.fromkeys(keys))


def _git_head(root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return ""
    return result.stdout.strip()


def _add_file(tar: tarfile.TarFile, source: Path, rel_path: str) -> None:
    info = tar.gettarinfo(str(source), arcname=rel_path)
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    with source.open("rb") as handle:
        tar.addfile(info, handle)


def _add_bytes(tar: tarfile.TarFile, rel_path: str, data: bytes) -> None:
    info = tarfile.TarInfo(rel_path)
    info.size = len(data)
    info.mtime = int(datetime.now(timezone.utc).timestamp())
    info.mode = 0o600
    tar.addfile(info, io.BytesIO(data))


def _safe_member_path(name: str) -> PurePosixPath:
    rel_path = PurePosixPath(name)
    if rel_path.is_absolute() or ".." in rel_path.parts:
        raise ValueError(f"unsafe backup member path: {name}")
    return rel_path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    create_parser = subparsers.add_parser("create")
    create_parser.add_argument("--root", type=Path, default=vault_root())
    create_parser.add_argument("--output-dir", type=Path, required=True)
    create_parser.add_argument("--service-unit", type=Path, default=DEFAULT_SERVICE_UNIT)
    create_parser.add_argument("--keep", type=int, default=1)

    verify_parser = subparsers.add_parser("verify")
    verify_parser.add_argument("archive", type=Path)
    verify_parser.add_argument("--expect-query", default="")

    restore_parser = subparsers.add_parser("restore")
    restore_parser.add_argument("archive", type=Path)
    restore_parser.add_argument("--target-root", type=Path, required=True)
    restore_parser.add_argument(
        "--force", action="store_true",
        help="Replace a non-Git directory and retain its contents at the reported previous_root.",
    )

    args = parser.parse_args(argv)
    if args.command == "create":
        archive = create_backup(args.root, args.output_dir, service_unit=args.service_unit, keep=args.keep)
        print(json.dumps({"archive": str(archive)}, indent=2))
        return 0
    if args.command == "verify":
        result = verify_backup(args.archive, expect_query=args.expect_query)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["ok"] else 1
    if args.command == "restore":
        print(json.dumps(restore_backup(args.archive, args.target_root, force=args.force), indent=2, sort_keys=True))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
