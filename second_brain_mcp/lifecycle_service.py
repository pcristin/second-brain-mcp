"""Lifecycle operations with explicit authorization and mutation ownership."""
from __future__ import annotations
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from .memory_lifecycle import MemoryLifecycle
from .project_writes import check_locked


@dataclass(frozen=True)
class LifecycleContext:
    root: Path
    read_snapshot: Callable[[], AbstractContextManager[int]]
    require_write: Callable[[], None]
    canonical_mutation: Callable[[], AbstractContextManager]
    lifecycle: Callable[[], MemoryLifecycle]
    commit: Callable[[list[str], str], dict]
    rebuild_index: Callable[[], dict]
    page_metadata: Callable[[str], dict]
    wikilink: Callable[[str, str], str]
    remove_index_links: Callable[[str, str], list[str]] | None = None


@dataclass(frozen=True)
class LifecycleService:
    context: LifecycleContext

    def memory_lifecycle_status(self) -> dict[str, Any]:
        with self.context.read_snapshot():
            return self.context.lifecycle().status()

    def retract_memory(self, path: str, *, reason: str) -> dict[str, Any]:
        self.context.require_write()
        with self.context.canonical_mutation():
            check_locked(self.context.root)
            result = self.context.lifecycle().retract(path, reason=reason)
            result["commit"] = self.context.commit(
                result["changed_paths"],
                "memory: retract memory",
            )
            result["index_refresh"] = self.context.rebuild_index()
            return result

    def restore_memory(self, path: str, *, reason: str) -> dict[str, Any]:
        self.context.require_write()
        with self.context.canonical_mutation():
            check_locked(self.context.root)
            result = self.context.lifecycle().restore(path, reason=reason)
            result["commit"] = self.context.commit(
                result["changed_paths"],
                "memory: restore memory",
            )
            result["index_refresh"] = self.context.rebuild_index()
            return result

    def forget_memory(
        self,
        path: str,
        *,
        reason: str,
        confirmation_digest: str = "",
        allow_protected: bool = False,
    ) -> dict[str, Any]:
        self.context.require_write()
        metadata = self.context.page_metadata(path)
        with self.context.canonical_mutation():
            check_locked(self.context.root)
            result = self.context.lifecycle().forget(
                path,
                reason=reason,
                confirmation_digest=confirmation_digest,
                allow_protected=allow_protected,
            )
            if result.get("requires_confirmation"):
                return result
            changed = [
                *result["changed_paths"],
                *(self.context.remove_index_links or self._remove_index_links)(path, metadata["title"]),
            ]
            result["changed_paths"] = list(dict.fromkeys(changed))
            result["commit"] = self.context.commit(
                result["changed_paths"],
                "memory: forget memory",
            )
            result["index_refresh"] = self.context.rebuild_index()
            return result

    def _remove_index_links(self, path: str, title: str) -> list[str]:
        link = self.context.wikilink(path, title)
        changed: list[str] = []
        for index in sorted((self.context.root / "wiki").rglob("index.md")):
            text = index.read_text(encoding="utf-8", errors="replace")
            updated = "\n".join(
                line for line in text.splitlines() if link not in line
            ) + ("\n" if text.endswith("\n") else "")
            if updated != text:
                index.write_text(updated, encoding="utf-8")
                changed.append(index.relative_to(self.context.root).as_posix())
        return changed
