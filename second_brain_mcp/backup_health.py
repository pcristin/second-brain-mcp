"""Local backup readiness; archive inspection does not restore or extract files."""
from dataclasses import dataclass
from functools import lru_cache
import json
import os
from pathlib import Path
import tarfile
from typing import Any, Callable
from .health_policy import backup_age_limit, backup_timestamp_age
from .vault_support import BACKUP_DIR_ENV, BACKUP_FORMAT_VERSION

BACKUP_MAX_AGE_ENV = 'SECOND_BRAIN_BACKUP_MAX_AGE_SECONDS'


@dataclass(frozen=True)
class BackupHealthContext:
    root: Path
    directory: Callable[[], Path | None] | None = None
    manifest: Callable[[Path], dict] | None = None


@dataclass(frozen=True)
class BackupHealthService:
    context: BackupHealthContext

    def status(self) -> dict[str, Any]:
        backup_dir = (self.context.directory or self.directory)()
        status: dict[str, Any] = {
            "configured": backup_dir is not None,
            "ok": False,
            "restore_ready": False,
            "age_seconds": None,
            "timestamp_valid": False,
            "backup_dir": str(backup_dir) if backup_dir is not None else "",
            "archive_count": 0,
            "latest_archive": "",
            "latest_created_at": "",
            "latest_age_seconds": None,
            "format_version": None,
            "file_count": 0,
            "disabled_reason": "" if backup_dir is not None else "backup_dir_unconfigured",
        }
        max_age_seconds, max_age_valid = backup_age_limit(os.environ.get(BACKUP_MAX_AGE_ENV))
        status["max_age_seconds"] = max_age_seconds
        status["max_age_valid"] = max_age_valid
        if backup_dir is None:
            return status
        archives = sorted(
            backup_dir.glob("second-brain-backup-*.tar.gz"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        status["archive_count"] = len(archives)
        if not archives:
            status["disabled_reason"] = "no_backup_archives"
            return status
        latest = archives[0]
        status["latest_archive"] = latest.name
        try:
            manifest = (self.context.manifest or self.manifest)(latest)
            files = manifest.get("files") if isinstance(manifest.get("files"), list) else []
            created_at = str(manifest.get("created_at") or "")
            status["latest_created_at"] = created_at
            age_seconds, timestamp_valid = backup_timestamp_age(created_at)
            status["age_seconds"] = age_seconds
            status["latest_age_seconds"] = age_seconds
            status["timestamp_valid"] = timestamp_valid
            status["format_version"] = manifest.get("format_version")
            status["file_count"] = len(files)
            status["restore_ready"] = (
                manifest.get("format_version") == BACKUP_FORMAT_VERSION
                and bool(files)
                and any(str(item.get("path", "")).startswith("wiki/") for item in files if isinstance(item, dict))
            )
            status["ok"] = bool(status["restore_ready"])
            if not status["ok"]:
                status["disabled_reason"] = "latest_backup_not_restore_ready"
        except (OSError, tarfile.TarError, KeyError, ValueError, json.JSONDecodeError) as exc:
            status["error"] = str(exc)
            status["disabled_reason"] = "latest_backup_unreadable"
        return status


    def directory(self) -> Path | None:
        configured = os.environ.get(BACKUP_DIR_ENV, "").strip()
        if configured:
            path = Path(configured)
            return path if path.is_absolute() else self.context.root / path
        local_backup_dir = self.context.root / "backups"
        if local_backup_dir.is_dir():
            return local_backup_dir
        documented_backup_dir = Path("/tmp/second-brain-backups")
        if documented_backup_dir.is_dir():
            return documented_backup_dir
        return None


    @staticmethod
    def manifest(archive: Path) -> dict[str, Any]:
        version = _archive_version(archive.stat())
        return json.loads(_manifest_bytes(archive, version))


def _archive_version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@lru_cache(maxsize=1)
def _manifest_bytes(archive: Path, version: tuple) -> bytes:
    # tar.getmember traverses the entire compressed archive. Reuse its result
    # only for the file version that was actually inspected.
    with archive.open("rb") as handle:
        if _archive_version(os.fstat(handle.fileno())) != version:
            raise OSError("backup changed before inspection")
        with tarfile.open(fileobj=handle, mode="r:gz") as tar:
            manifest = tar.extractfile("manifest.json")
            if manifest is None:
                raise ValueError("backup archive is missing manifest.json")
            payload = manifest.read()
        if _archive_version(os.fstat(handle.fileno())) != version:
            raise OSError("backup changed during inspection")
    return payload
