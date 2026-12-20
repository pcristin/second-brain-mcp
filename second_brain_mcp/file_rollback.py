"""Small file snapshot boundary for atomic Git-backed vault mutations."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class FileSnapshot:
    working_tree: bytes | None
    index_records: bytes | None


def reject_symlink_path(root: Path, rel: str) -> Path:
    """Return a lexical vault path only when no existing component is a link."""

    target = root / rel
    current = root
    for part in Path(rel).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"vault mutation path contains symlink: {rel}")
    return target


def snapshot_files(
    root: Path,
    rel_paths: list[str],
) -> dict[str, FileSnapshot]:
    snapshots = {}
    git_backed = (root / ".git").exists()
    for rel in dict.fromkeys(rel_paths):
        path = reject_symlink_path(root, rel)
        records = None
        if git_backed:
            result = subprocess.run(
                ["git", "ls-files", "--stage", "-z", "--", rel],
                cwd=root,
                capture_output=True,
                check=False,
            )
            if result.returncode != 0:
                raise RuntimeError("could not snapshot Git index")
            records = result.stdout
        snapshots[rel] = FileSnapshot(
            working_tree=path.read_bytes() if path.is_file() else None,
            index_records=records,
        )
    return snapshots


def rollback_files(
    root: Path,
    snapshots: dict[str, FileSnapshot | bytes | None],
) -> None:
    exact = all(
        isinstance(snapshot, FileSnapshot)
        for snapshot in snapshots.values()
    )
    for rel, snapshot in snapshots.items():
        previous = (
            snapshot.working_tree
            if isinstance(snapshot, FileSnapshot)
            else snapshot
        )
        path = root / rel
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(previous)
    for rel in sorted(
        snapshots,
        key=lambda item: item.count("/"),
        reverse=True,
    ):
        parent = (root / rel).parent
        while parent != root:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
    if exact and (root / ".git").exists():
        _restore_exact_index(root, snapshots)
    elif (root / ".git").exists():
        _restore_index_from_worktree(root, snapshots)


def _restore_exact_index(
    root: Path,
    snapshots: dict[str, FileSnapshot | bytes | None],
) -> None:
    paths = list(snapshots)
    removed = subprocess.run(
        ["git", "update-index", "--force-remove", "--", *paths],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )
    if removed.returncode != 0:
        raise RuntimeError(
            "rollback restored files but failed to clear Git index"
        )
    records = b"".join(
        snapshot.index_records or b""
        for snapshot in snapshots.values()
        if isinstance(snapshot, FileSnapshot)
    )
    if not records:
        return
    restored = subprocess.run(
        ["git", "update-index", "-z", "--index-info"],
        cwd=root,
        input=records,
        capture_output=True,
        check=False,
    )
    if restored.returncode != 0:
        raise RuntimeError(
            "rollback restored files but failed to restore Git index"
        )


def _restore_index_from_worktree(
    root: Path,
    snapshots: dict[str, FileSnapshot | bytes | None],
) -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "--cached", "--", *snapshots],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )
    if tracked.returncode != 0:
        raise RuntimeError(
            "rollback restored files but could not inspect Git index"
        )
    tracked_paths = set(tracked.stdout.splitlines())
    cleanup_paths = [
        rel
        for rel in snapshots
        if (root / rel).exists() or rel in tracked_paths
    ]
    if not cleanup_paths:
        return
    result = subprocess.run(
        ["git", "add", "-A", "--", *cleanup_paths],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "rollback restored files but failed to restore Git index"
        )
