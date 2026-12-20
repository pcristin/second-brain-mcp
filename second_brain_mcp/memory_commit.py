"""Exact-path legacy commits and narrowly scoped save-event dependencies.

Callers own mutation locks. Recoverable canonical edits use memory_operations;
this Git writer retains legacy capture/review compatibility and staging policy.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess
from typing import Any, Callable

from .triage_config import TriageConfig


@dataclass(frozen=True)
class SaveEventContext:
    root: Path
    triage_config: TriageConfig


@dataclass(frozen=True)
class CommitContext(SaveEventContext):
    # Compatibility port consumed by commit_with_triage; no other Vault access.
    _git_commit_without_triage: Callable[[list[str], str], dict[str, Any]]


@dataclass(frozen=True)
class MemoryCommitService:
    context: CommitContext

    def commit(self, rel_paths: list[str], message: str) -> dict[str, Any]:
        from .triage_save_events import commit_with_triage
        return commit_with_triage(self.context, rel_paths, message)


@dataclass(frozen=True)
class GitCommitService:
    root: Path

    def commit(self, rel_paths: list[str], message: str) -> dict[str, Any]:
        if not (self.root / ".git").exists():
            return {"committed": False, "reason": "not a git repository"}
        tracked_paths = []
        ignored_paths = []
        for rel_path in dict.fromkeys(rel_paths):
            ignored = subprocess.run(
                ["git", "check-ignore", "-q", "--", rel_path],
                cwd=self.root,
                check=False,
            )
            if ignored.returncode == 0:
                ignored_paths.append(rel_path)
            else:
                tracked_paths.append(rel_path)
        if not tracked_paths:
            return {"committed": False, "reason": "no tracked paths to commit", "ignored": ignored_paths}
        add = subprocess.run(
            ["git", "add", "--", *tracked_paths],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=False,
        )
        if add.returncode != 0:
            raise ValueError(f"git add failed: {add.stderr.strip()}")
        commit = subprocess.run(
            ["git", "--literal-pathspecs", "commit", "--only", "--no-gpg-sign", "-m", message, "--", *tracked_paths],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=False,
        )
        if commit.returncode != 0:
            return {"committed": False, "reason": commit.stderr.strip() or commit.stdout.strip()}
        rev = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=True,
        )
        return {"committed": True, "rev": rev.stdout.strip()}
