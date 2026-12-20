"""Exact-path Git commits for recoverable memory operations."""

from __future__ import annotations

from .recall_diagnostics import measure_write_step
import hashlib
import json
import os
from pathlib import Path
import subprocess
import uuid
from typing import Callable, Iterable


class GitOperationError(RuntimeError):
    pass


def current_head(root: Path) -> str:
    return _git_text(root, "rev-parse", "HEAD").strip()


def current_branch_ref(root: Path) -> str:
    result = _git(root, "symbolic-ref", "-q", "HEAD", check=False)
    if result.returncode != 0:
        raise GitOperationError("memory operations require an attached branch")
    return result.stdout.decode("utf-8", errors="replace").strip()


def validate_repository(root: Path) -> None:
    result = _git(root, "rev-parse", "--show-toplevel", check=False)
    if result.returncode != 0:
        raise ValueError("memory operations require a Git working tree")
    reported = Path(result.stdout.decode("utf-8", errors="replace").strip()).resolve()
    if reported != Path(root).resolve():
        raise ValueError("vault root must be the Git working tree root")


def staged_paths(root: Path) -> set[str]:
    result = _git(root, "diff", "--cached", "--name-only", "-z")
    return {item.decode("utf-8") for item in result.stdout.split(b"\0") if item}


def staged_paths_against(root: Path, base: str, paths: Iterable[str]) -> set[str]:
    ordered = sorted(set(paths))
    if not ordered:
        return set()
    result = _git(
        root,
        "--literal-pathspecs",
        "diff",
        "--no-renames",
        "--cached",
        "--name-only",
        "-z",
        base,
        "--",
        *ordered,
    )
    return {item.decode("utf-8") for item in result.stdout.split(b"\0") if item}


def reconcile_operation_index(root: Path, base: str, commit: str, paths: list[str]) -> bool:
    """Fast-forward affected index entries from either known state, preserving other staging."""
    from .operation_index import discard_interrupted_index
    discard_interrupted_index(root, commit)
    if _git_text(root, "rev-parse", commit + "^").strip() != base:
        return False
    changed = _git(root, "diff", "--no-renames", "--name-only", "-z", base, commit).stdout
    touched = {entry.decode("utf-8") for entry in changed.split(b"\0") if entry}
    if not touched.issubset(paths):
        return False
    later_edits = _git(root, "--literal-pathspecs", "diff", "--quiet",
                       commit, "HEAD", "--", *paths, check=False)
    if later_edits.returncode:
        return False
    different = staged_paths_against(root, commit, paths)
    if not different:
        return True
    if different & staged_paths_against(root, base, paths):
        return False
    return advance_operation_index(root, base, commit)


@measure_write_step("git_index")
def advance_operation_index(root: Path, base: str, commit: str, *, paths=None, fault_point=None, image=None) -> bool:
    if paths:
        from .operation_index import advance_selected
        try:
            if advance_selected(root, base, commit, paths, _git, fault_point=fault_point, image=image):
                return True
        except (GitOperationError, FileNotFoundError):
            pass  # Git can retry from the live index after a concurrent replacement.
    # Git checks and updates the changed entries under its own index lock.
    # -i leaves the working tree alone, including any unrelated unstaged edits.
    return _git(root, "read-tree", "-i", "-m", base, commit, check=False).returncode == 0


def history_in_git(root: Path, base: str, relative: str) -> bool:
    indexed = _git(root, "--literal-pathspecs", "ls-files", "-z", "--", relative).stdout
    committed = _git(root, "--literal-pathspecs", "ls-tree", "-z", base, "--", relative).stdout
    return bool(indexed or committed)


@measure_write_step("git_commit")
def commit_exact_paths(
    root: Path,
    paths: Iterable[str],
    *,
    expected_head: str,
    operation_id: str,
    manifest_hash: str,
    kind: str,
    fault_point: Callable[[str], None],
    capture_plan=None,
) -> str:
    ordered = sorted(set(paths))
    if not ordered:
        raise ValueError("operation commit has no paths")
    if current_head(root) != expected_head:
        raise GitOperationError("canonical branch changed before commit")
    ref = current_branch_ref(root)
    cache = Path(root) / ".second-brain-cache" / "memory-operations"
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    index_path = cache / f"index-{os.getpid()}-{uuid.uuid4().hex}"
    env = {**os.environ, "GIT_INDEX_FILE": index_path.as_posix()}
    try:
        tree = None
        # Large operation archives make a complete temporary Git index expensive.
        # Other Git layouts and small repositories use the conventional index.
        real_index = root / ".git" / "index"
        from .operation_index import MIN_INDEX_BYTES
        if capture_plan is not None:
            from .prepared_capture_git import publish_tree
            try:
                tree = publish_tree(root, capture_plan, expected_head, ref, ordered)
            except (GitOperationError, OSError):
                pass  # A raced path, changed Git setting, or unavailable scratch space.
        if tree is None and kind in {"capture", "triage"} and real_index.is_file() and real_index.stat().st_size >= MIN_INDEX_BYTES:
            from .operation_tree import replace_tree_paths
            tree = replace_tree_paths(root, expected_head, ordered, env, _git)
        if tree is None:
            _git(root, "read-tree", expected_head, env=env)
            _git(root, "--literal-pathspecs", "add", "--force", "--", *ordered, env=env)
            tree = _git_text(root, "write-tree", env=env).strip()
        message = (
            f"memory: {kind}\n\n"
            f"Operation-ID: {operation_id}\n"
            f"Manifest-SHA256: {manifest_hash}\n"
        )
        commit = _git_text(
            root,
            "-c",
            "commit.gpgsign=false",
            "commit-tree",
            tree,
            "-p",
            expected_head,
            "-F",
            "-",
            env=env,
            input_bytes=message.encode("utf-8"),
        ).strip()
        fault_point("before_ref_update")
        update = _git(root, "update-ref", ref, commit, expected_head, check=False)
        if update.returncode != 0:
            raise GitOperationError("canonical branch changed during commit")
        return commit
    finally:
        index_path.unlink(missing_ok=True)


def update_real_index(root: Path, paths: Iterable[str]) -> None:
    ordered = sorted(set(paths))
    if not ordered:
        return
    result = _git(
        root,
        "--literal-pathspecs",
        "reset",
        "--quiet",
        "HEAD",
        "--",
        *ordered,
        check=False,
    )
    if result.returncode != 0:
        raise GitOperationError("operation committed but its index entries need recovery")


def find_operation_commit(
    root: Path,
    *,
    operation_id: str,
    manifest_hash: str,
    changes: list[dict[str, str]],
    manifest_path: str,
) -> str | None:
    needle = f"Operation-ID: {operation_id}"
    commits = _git_text(
        root,
        "log",
        "--all",
        "--format=%H",
        "--fixed-strings",
        "--grep=" + needle,
        check=False,
    ).splitlines()
    for commit in commits:
        body = _git_text(root, "show", "-s", "--format=%B", commit, check=False)
        if f"Manifest-SHA256: {manifest_hash}" not in body.splitlines():
            continue
        try:
            manifest_data = _git(root, "show", f"{commit}:{manifest_path}").stdout
            manifest = json.loads(manifest_data)
        except GitOperationError:
            continue
        except (ValueError, TypeError):
            continue
        claimed_hash = manifest.get("manifest_sha256")
        unhashed = dict(manifest)
        unhashed.pop("manifest_sha256", None)
        canonical = (
            json.dumps(
                unhashed, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
            + "\n"
        ).encode("utf-8")
        if claimed_hash != manifest_hash or hashlib.sha256(canonical).hexdigest() != claimed_hash:
            continue
        for change in changes:
            try:
                content = _git(root, "show", f"{commit}:{change['path']}").stdout
            except GitOperationError:
                break
            if hashlib.sha256(content).hexdigest() != change["after_sha256"]:
                break
        else:
            return commit
    return None


def is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    result = _git(root, "merge-base", "--is-ancestor", ancestor, descendant, check=False)
    return result.returncode == 0


def _git_text(
    root: Path,
    *args: str,
    env: dict[str, str] | None = None,
    input_bytes: bytes | None = None,
    check: bool = True,
) -> str:
    result = _git(root, *args, env=env, input_bytes=input_bytes, check=check)
    return result.stdout.decode("utf-8", errors="replace")


def _git(
    root: Path,
    *args: str,
    env: dict[str, str] | None = None,
    input_bytes: bytes | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        env=env,
        input=input_bytes,
        capture_output=True,
        check=False,
    )
    if check and result.returncode != 0:
        raise GitOperationError("Git could not complete the memory operation")
    return result
