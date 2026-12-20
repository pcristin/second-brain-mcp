"""Generation-aware index freshness, incremental refresh and rebuild admission."""
from __future__ import annotations
import contextlib
from contextlib import closing
from dataclasses import dataclass
import sqlite3
from typing import Any
from .index_context import IndexManagementContext
from .recall_diagnostics import measure_local_recall_step
from .vault_refresh import active_recall_refresh
from .vault_support import RETRIEVAL_CHUNK_ID_VERSION, RETRIEVAL_POLICY_VERSION


class IndexRefreshContended(TimeoutError):
    """The source or index changed during every refresh attempt."""


@contextlib.contextmanager
def _refresh_admission(lock):
    with contextlib.ExitStack() as stack:
        with measure_local_recall_step("freshness_wait"):
            value = stack.enter_context(lock)
        yield value


@dataclass(frozen=True)
class IndexManagementService:
    context: IndexManagementContext

    def rebuild(
        self,
        *,
        page_hashes: dict[str, str] | None = None,
        page_texts: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        memo = active_recall_refresh(self.context.root)
        memo_lock = memo.lock if memo is not None else contextlib.nullcontext()
        # Memo publication below must follow the same memo-before-mutation
        # order as incremental refresh, including direct/fallback rebuilds.
        with self.context.read_snapshot(), memo_lock:
            with self.context.mutation():
                refresher = self.context.refresher
                if page_hashes is None or page_texts is None:
                    page_hashes, page_texts = refresher.scan_wiki({})
                generation = self.context.index_generation() + 1
                path = self.context.database_path
                refresher._set_refresh_state(path, "updating")
                result = self.context.rebuild_snapshot(
                    page_hashes=page_hashes,
                    page_texts=page_texts,
                    generation=generation,
                )
                if memo is not None:
                    with memo.lock:
                        memo.index_generation = str(generation)
                        memo.fingerprint = refresher.fingerprint(page_hashes)
                        memo.page_hashes = page_hashes
                        memo.result = True
                return result

    def refresh_changed(
        self,
        changed_paths: set[str],
        page_hashes: dict[str, str],
        page_texts: dict[str, str],
        fingerprint: str,
        old_generation: int,
    ) -> dict[str, Any]:
        with self.context.thread_lock:
            return self.context.refresher.refresh_changed_pages(
                self.context.database_path,
                changed_paths,
                page_hashes,
                page_texts,
                fingerprint,
                old_generation,
            )

    def generation(self) -> int:
        path = self.context.database_path
        if not path.exists():
            return 0
        try:
            with closing(sqlite3.connect(path)) as conn, conn:
                row = conn.execute(
                    "SELECT value FROM index_metadata WHERE key = 'index_generation'"
                ).fetchone()
            return int(row[0]) if row is not None else 0
        except (OSError, sqlite3.Error, TypeError, ValueError):
            return 0

    def page_hashes(
        self,
        previous_hashes: dict[str, str] | None = None,
    ) -> tuple[dict[str, str], dict[str, str]]:
        return self.context.refresher.scan_wiki(previous_hashes)

    def fingerprint(
        self,
        page_hashes: dict[str, str] | None = None,
    ) -> str:
        refresher = self.context.refresher
        if page_hashes is None:
            page_hashes, _ = refresher.scan_wiki(None)
        return refresher.fingerprint(page_hashes)

    def is_fresh(self, conn: sqlite3.Connection, *, locked_check=None) -> bool:
        memo = active_recall_refresh(self.context.root)
        memo_lock = memo.lock if memo is not None else contextlib.nullcontext()
        # Refresh already takes memo before mutation. A parallel local reader
        # must not hold mutation while waiting for that same request memo.
        with self.context.read_index(memo_lock):
            return (locked_check or self.is_fresh_locked)(conn)

    def is_fresh_locked(self, conn: sqlite3.Connection) -> bool:
        try:
            rows = conn.execute(
                "SELECT key, value FROM index_metadata WHERE key IN (?, ?, ?, ?, ?)",
                (
                    "wiki_fingerprint",
                    "chunk_identity_version",
                    "retrieval_policy_version",
                    "refresh_state",
                    "index_generation",
                ),
            ).fetchall()
        except (OSError, sqlite3.Error):
            return False
        metadata = dict(rows)
        if metadata.get("refresh_state") != "ready":
            return False
        memo = active_recall_refresh(self.context.root)
        generation = metadata.get("index_generation", "0")
        fingerprint = None
        if memo is not None:
            with memo.lock:
                if (
                    memo.index_generation == generation
                    and memo.fingerprint is not None
                ):
                    fingerprint = memo.fingerprint
        if fingerprint is None:
            fingerprint = self.context.fingerprint()
        return (
            metadata.get("wiki_fingerprint") == fingerprint
            and metadata.get("chunk_identity_version") == RETRIEVAL_CHUNK_ID_VERSION
            and metadata.get("retrieval_policy_version")
            == RETRIEVAL_POLICY_VERSION
        )

    def ensure_fresh(self) -> bool:
        try:
            return self.refresh_status() is not None
        except IndexRefreshContended:
            return False

    def refresh_status(self) -> str | None:
        """Return the refresh strategy, or None without a usable index."""
        path = self.context.database_path
        if not path.exists():
            return None
        memo = active_recall_refresh(self.context.root)
        memo_lock = memo.lock if memo is not None else contextlib.nullcontext()
        with _refresh_admission(memo_lock):
            refresher = self.context.refresher
            for _attempt in range(3):
                with _refresh_admission(self.context.read_snapshot()) as source_generation:
                    with _refresh_admission(self.context.thread_lock):
                        try:
                            with closing(sqlite3.connect(path)) as conn, conn:
                                self.context.ensure_schema(conn)
                                metadata = dict(
                                    conn.execute(
                                        "SELECT key, value FROM index_metadata"
                                    ).fetchall()
                                )
                        except (OSError, sqlite3.Error, ValueError):
                            return None

                        generation = metadata.get("index_generation", "0")
                        if (
                            memo is not None
                            and memo.source_generation == source_generation
                            and memo.index_generation == generation
                            and memo.result is not None
                        ):
                            return "fresh" if memo.result else None

                stored_hashes = refresher.decode_manifest(
                    metadata.get("wiki_page_hashes")
                )
                versions_match = (
                    metadata.get("chunk_identity_version")
                    == RETRIEVAL_CHUNK_ID_VERSION
                    and metadata.get("retrieval_policy_version")
                    == RETRIEVAL_POLICY_VERSION
                )
                can_patch = (
                    metadata.get("refresh_state") == "ready"
                    and stored_hashes is not None
                    and versions_match
                    and metadata.get("wiki_fingerprint")
                    == refresher.fingerprint(stored_hashes)
                )
                scan_key = (
                    self.context.root.as_posix(),
                    source_generation,
                    generation,
                    str(metadata.get("wiki_page_hashes") or ""),
                )
                with refresher.shared_scan_wiki(
                    stored_hashes if can_patch else None,
                    scan_key,
                ) as scan_result:
                    page_hashes, page_texts = scan_result
                    fingerprint = self.context.fingerprint(page_hashes)

                    with _refresh_admission(self.context.read_snapshot()) as current_source_generation:
                        if current_source_generation != source_generation:
                            continue
                        # A matching scan only validates the index. It must not
                        # queue behind unrelated vault writes. Changed pages still
                        # use root-wide mutation admission before updating SQLite.
                        unchanged = can_patch and stored_hashes == page_hashes
                        admission = (
                            self.context.thread_lock
                            if unchanged else self.context.mutation()
                        )
                        with _refresh_admission(admission):
                            try:
                                with closing(sqlite3.connect(path)) as conn, conn:
                                    self.context.ensure_schema(conn)
                                    current_metadata = dict(
                                        conn.execute(
                                            "SELECT key, value FROM index_metadata"
                                        ).fetchall()
                                    )
                            except (OSError, sqlite3.Error, ValueError):
                                return None

                            if unchanged and any(
                                current_metadata.get(key) != metadata.get(key)
                                for key in (
                                    "refresh_state", "index_generation", "wiki_page_hashes",
                                    "wiki_fingerprint", "chunk_identity_version",
                                    "retrieval_policy_version",
                                )
                            ):
                                # Rebuilds mark updating before advancing generation.
                                # Retry so that path uses write admission if required.
                                continue
                            current_generation = current_metadata.get(
                                "index_generation", "0"
                            )
                            outcome = "fresh"
                            if current_generation != generation:
                                current_hashes = refresher.decode_manifest(
                                    current_metadata.get("wiki_page_hashes")
                                )
                                current_index_matches = (
                                    current_metadata.get("refresh_state") == "ready"
                                    and current_hashes == page_hashes
                                    and current_metadata.get("wiki_fingerprint") == fingerprint
                                    and current_metadata.get("chunk_identity_version")
                                    == RETRIEVAL_CHUNK_ID_VERSION
                                    and current_metadata.get("retrieval_policy_version")
                                    == RETRIEVAL_POLICY_VERSION
                                )
                                if not current_index_matches:
                                    continue
                                result = True
                            elif unchanged:
                                result = metadata.get("wiki_fingerprint") == fingerprint
                            elif can_patch:
                                changed_paths = set(stored_hashes or {}) | set(page_hashes)
                                changed_paths = {
                                    rel_path
                                    for rel_path in changed_paths
                                    if (stored_hashes or {}).get(rel_path)
                                    != page_hashes.get(rel_path)
                                }
                                if not refresher.changed_pages_still_match(
                                    page_hashes,
                                    changed_paths,
                                ):
                                    continue
                                else:
                                    try:
                                        outcome = "incremental"
                                        with measure_local_recall_step("freshness_update"):
                                            self.context.refresh_changed(
                                                changed_paths,
                                                page_hashes,
                                                page_texts,
                                                fingerprint,
                                                int(generation),
                                            )
                                        result = True
                                    except (OSError, sqlite3.Error, ValueError):
                                        result = False
                            else:
                                try:
                                    outcome = "rebuilt"
                                    with measure_local_recall_step("freshness_update"):
                                        self.context.rebuild_index(
                                            page_hashes=page_hashes,
                                            page_texts=page_texts,
                                        )
                                    result = True
                                except (OSError, sqlite3.Error, ValueError):
                                    result = False

                            if memo is not None:
                                memo.source_generation = current_source_generation
                                memo.index_generation = str(self.context.index_generation())
                                memo.fingerprint = fingerprint
                                memo.page_hashes = page_hashes
                                memo.page_texts = page_texts
                                memo.result = result
                            return outcome if result else None

            raise IndexRefreshContended("index changed during three refresh attempts")
