"""Page-level retrieval refresh helpers shared by recall and index rebuilds."""

from __future__ import annotations

import contextvars
from collections import Counter
from concurrent.futures import Future
import hashlib
import json
import os
import re
import sqlite3
import threading
from contextlib import contextmanager, closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .recall_diagnostics import measure_local_recall_step
from .navigation_append import navigation_appends
from .navigation_graph import apply_reference_append
from .refresh_embeddings import reconcile_embeddings
from .refresh_chunk_prefix import indexed_prefixes, remove_chunk_suffix
from .claim_extraction import extract_page_intelligence
from .retrieval_refresh_context import RefreshContext
from .taxonomy_index import replace_taxonomy_document
from .memory_taxonomy import taxonomy_metadata, taxonomy_search_text
from .trust_policy import can_influence_default_recall, trust_zone_for_path



class ScannedPageTexts(dict[str, str]):
    """Exact source text with optional recent ordering from the same open files."""

    def __init__(self):
        super().__init__()
        self.recent_pages: list[tuple[float, str]] = []


@dataclass
class RecallRefreshMemo:
    """Freshness evidence shared only by the ports in one recall request."""

    root: str
    lock: threading.RLock = field(default_factory=threading.RLock)
    source_generation: int | None = None
    index_generation: str | None = None
    fingerprint: str | None = None
    page_hashes: dict[str, str] | None = None
    page_texts: dict[str, str] | None = None
    result: bool | None = None
    include_recent: bool = False


_ACTIVE_RECALL_REFRESH: contextvars.ContextVar[RecallRefreshMemo | None] = (
    contextvars.ContextVar("second_brain_recall_refresh", default=None)
)
_WIKI_SCAN_FLIGHTS_LOCK = threading.Condition(threading.Lock())


@dataclass
class _WikiScanFlight:
    future: Future[tuple[dict[str, str], dict[str, str]]] = field(default_factory=Future)
    users: int = 0


_WIKI_SCAN_FLIGHTS: dict[tuple[str, int, str, str], _WikiScanFlight] = {}


@contextmanager
def bind_recall_refresh(memo: RecallRefreshMemo) -> Iterator[None]:
    token = _ACTIVE_RECALL_REFRESH.set(memo)
    try:
        yield
    finally:
        _ACTIVE_RECALL_REFRESH.reset(token)


def active_recall_refresh(root: Path) -> RecallRefreshMemo | None:
    memo = _ACTIVE_RECALL_REFRESH.get()
    if memo is None or memo.root != Path(root).as_posix():
        return None
    return memo


class RetrievalPageRefresher:
    def __init__(self, context: RefreshContext) -> None:
        self.context = context
        self.root = Path(context.root)

    def scan_wiki(
        self,
        previous_hashes: dict[str, str] | None,
    ) -> tuple[dict[str, str], dict[str, str]]:
        hashes: dict[str, str] = {}
        memo = active_recall_refresh(self.root)
        include_recent = memo is not None and memo.include_recent
        page_texts = ScannedPageTexts() if include_recent else {}
        recent = []
        wiki = self.root / "wiki"
        if not wiki.exists():
            return hashes, page_texts

        # Walking sorted directory entries preserves the snapshot order used by
        # attribution while avoiding a Path object and a second walk per page.
        def visit(directory, prefix, ancestry):
            with os.scandir(directory) as entries:
                children = list(entries)
            if include_recent:
                # Path.rglob emits siblings before their descendants, in
                # scandir order. Keep that tie-break separately from the
                # sorted manifest used by attribution.
                positions = {entry: i for i, entry in enumerate(children)}
                directory_order = (ancestry[:-1], ancestry[-1] if ancestry else -1)
            for entry in sorted(children, key=lambda entry: entry.name):
                rel_path = prefix + entry.name
                if entry.is_dir(follow_symlinks=False):
                    visit(entry.path, rel_path + "/", ancestry + (positions[entry],) if include_recent else ())
                elif entry.name.endswith(".md"):
                    with open(entry.path, "rb") as handle:
                        contents = handle.read()
                        if include_recent:
                            mtime = os.fstat(handle.fileno()).st_mtime
                            recent.append((-mtime, directory_order, positions[entry], rel_path))
                    hashes[rel_path] = hashlib.sha256(contents).hexdigest()
                    page_texts[rel_path] = contents.decode("utf-8", errors="replace")

        visit(wiki, "wiki/", ())
        if include_recent:
            page_texts.recent_pages = [(-mtime, path) for mtime, _, _, path in sorted(recent)]
        return hashes, page_texts

    @contextmanager
    def shared_scan_wiki(
        self,
        previous_hashes: dict[str, str] | None,
        key: tuple[str, int, str, str],
    ) -> Iterator[tuple[dict[str, str], dict[str, str]]]:
        with _WIKI_SCAN_FLIGHTS_LOCK:
            flight = _WIKI_SCAN_FLIGHTS.get(key)
            owner = flight is None
            if flight is None:
                flight = _WikiScanFlight()
                _WIKI_SCAN_FLIGHTS[key] = flight
            flight.users += 1
            _WIKI_SCAN_FLIGHTS_LOCK.notify_all()

        try:
            if owner:
                try:
                    with measure_local_recall_step("freshness_scan"):
                        flight.future.set_result(self.scan_wiki(previous_hashes))
                except BaseException as exc:
                    flight.future.set_exception(exc)
            with measure_local_recall_step("freshness_wait"):
                result = flight.future.result()
            yield result
        finally:
            with _WIKI_SCAN_FLIGHTS_LOCK:
                flight.users -= 1
                if flight.users == 0 and _WIKI_SCAN_FLIGHTS.get(key) is flight:
                    del _WIKI_SCAN_FLIGHTS[key]
                _WIKI_SCAN_FLIGHTS_LOCK.notify_all()

    def changed_pages_still_match(
        self,
        page_hashes: dict[str, str],
        changed_paths: set[str],
    ) -> bool:
        for rel_path in changed_paths:
            path = self.root / rel_path
            try:
                current_hash = hashlib.sha256(path.read_bytes()).hexdigest()
            except FileNotFoundError:
                if rel_path not in page_hashes:
                    continue
                return False
            except OSError:
                return False
            if page_hashes.get(rel_path) != current_hash:
                return False
        return True

    @staticmethod
    def fingerprint(page_hashes: dict[str, str]) -> str:
        digest = hashlib.sha256()
        for rel_path, content_hash in sorted(page_hashes.items()):
            digest.update(rel_path.encode("utf-8"))
            digest.update(b"\0")
            digest.update(content_hash.encode("ascii"))
            digest.update(b"\0")
        return digest.hexdigest()

    @staticmethod
    def encode_manifest(page_hashes: dict[str, str]) -> str:
        return json.dumps(page_hashes, ensure_ascii=True, sort_keys=True, separators=(",", ":"))

    @staticmethod
    def decode_manifest(raw: str | None) -> dict[str, str] | None:
        if not raw:
            return None
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if not isinstance(value, dict):
            return None
        for rel_path, content_hash in value.items():
            if (
                not isinstance(rel_path, str)
                or not rel_path.startswith("wiki/")
                or not rel_path.endswith(".md")
                or ".." in rel_path.split("/")
                or not isinstance(content_hash, str)
                or re.fullmatch(r"[0-9a-f]{64}", content_hash) is None
            ):
                return None
        return value

    def parse_page(
        self,
        rel_path: str,
        text: str,
        *, resume=None,
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        frontmatter = self.context.frontmatter(text) or {}
        if str(frontmatter.get("retracted_at") or "").strip():
            return None, []
        trust_zone = trust_zone_for_path(rel_path, frontmatter)
        if not can_influence_default_recall(trust_zone):
            return None, []

        page_path = self.root / rel_path
        title = self.context.title(text.splitlines(), page_path)
        body = self.context.strip_frontmatter(text)
        taxonomy_text = taxonomy_search_text(frontmatter)
        page = {
            "path": rel_path,
            "title": title,
            "page_type": frontmatter.get("type") or self.context.infer_page_type(rel_path),
            "status": frontmatter.get("status", "unknown"),
            "scope": frontmatter.get("scope", "global"),
            "privacy": frontmatter.get("privacy", "personal"),
            **taxonomy_metadata(frontmatter),
            "valid_from": frontmatter.get("valid_from", ""),
            "valid_until": frontmatter.get("valid_until", ""),
            "supersedes": frontmatter.get("supersedes", ""),
            "superseded_by": frontmatter.get("superseded_by", ""),
            "trust_zone": trust_zone.value,
            "snippet": self.context.first_snippet(body),
            "content_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "embedding_text": f"{title}\n{body[:4000]}" + (f"\n{taxonomy_text}" if taxonomy_text else ""),
        }

        chunks: list[dict[str, Any]] = []
        current_heading = title
        if resume is not None:
            previous, body, heading = resume
            chunks = [{**page, **row} for row in previous]
            current_heading = heading or title
        ordinal = len(chunks)
        current_lines: list[str] = []
        identity_counts = Counter((row["heading"], row["text"]) for row in chunks)
        for line in body.splitlines():
            if line.startswith("#"):
                if "\n".join(current_lines).strip():
                    ordinal = self.context.append_chunks(
                        chunks,
                        page,
                        ordinal,
                        current_heading,
                        "\n".join(current_lines),
                        identity_counts,
                    )
                current_lines = []
                current_heading = line.lstrip("#").strip() or title
                continue
            current_lines.append(line)
        if "\n".join(current_lines).strip():
            self.context.append_chunks(
                chunks,
                page,
                ordinal,
                current_heading,
                "\n".join(current_lines),
                identity_counts,
            )
        return page, [chunk for chunk in chunks if chunk["text"].strip()]

    def retracted_paths(self, page_texts: dict[str, str]) -> set[str]:
        paths = set()
        for rel_path, text in page_texts.items():
            frontmatter = self.context.frontmatter(text) or {}
            if str(frontmatter.get("retracted_at") or "").strip():
                paths.add(rel_path)
        return paths

    def refresh_changed_pages(
        self,
        database: Path,
        changed_paths: set[str],
        page_hashes: dict[str, str],
        page_texts: dict[str, str],
        fingerprint: str,
        old_generation: int,
    ) -> dict[str, Any]:
        resumes = navigation_appends(database, changed_paths, page_texts)
        updates = {
            rel_path: (*self.parse_page(rel_path, page_texts[rel_path], **(
                {"resume": resumes[rel_path].chunk_resume} if rel_path in resumes else {})), page_texts[rel_path])
            if rel_path in page_texts
            else (None, [], None)
            for rel_path in sorted(changed_paths)
        }
        path = Path(database)
        path.parent.mkdir(parents=True, exist_ok=True)
        prefixes = indexed_prefixes(path, updates, self.context.fts_text)
        now = datetime.now(timezone.utc).isoformat()
        document_rows: list[tuple[Any, ...]] = []
        chunk_rows: list[tuple[Any, ...]] = []
        fts_rows: list[tuple[Any, ...]] = []
        entities: dict[str, dict[str, str]] = {}
        entity_links: list[tuple[str, str, str, str, str, float]] = []

        for rel_path, (page, chunks, _text) in updates.items():
            if page is None or not chunks:
                continue
            content_hashes = [chunk["content_hash"] for chunk in chunks]
            document_rows.append(
                (
                    rel_path,
                    page["title"],
                    page["page_type"],
                    page["status"],
                    page["privacy"],
                    hashlib.sha256("|".join(content_hashes).encode("utf-8")).hexdigest(),
                    now,
                    page.get("valid_from", ""),
                    page.get("valid_until", ""),
                    page.get("supersedes", ""),
                    page.get("superseded_by", ""),
                    page.get("trust_zone", "canonical"),
                )
            )
            for chunk in chunks[prefixes.get(rel_path, 0):]:
                chunk_rows.append(
                    (
                        chunk["chunk_id"],
                        rel_path,
                        chunk["ordinal"],
                        chunk["heading"],
                        chunk["text"],
                        chunk["content_hash"],
                        chunk["embedding_hash"],
                    )
                )
                fts_rows.append(
                    (
                        chunk["chunk_id"],
                        chunk["title"],
                        chunk["heading"],
                        self.context.fts_text(chunk),
                    )
                )
                searchable_text = "\n".join(
                    [chunk["title"], chunk["heading"], chunk["page_type"], chunk["text"]]
                )
                for entity in self.context.extract_entities(searchable_text):
                    entity_id = self.context.entity_id(entity["kind"], entity["canonical_name"])
                    entities.setdefault(entity_id, {"entity_id": entity_id, **entity})
                    link_id = hashlib.sha256(
                        f"{entity_id}|{rel_path}|{chunk['chunk_id']}|chunk".encode("utf-8")
                    ).hexdigest()
                    entity_links.append((link_id, entity_id, rel_path, chunk["chunk_id"], "chunk", 1.0))

        store = self.context.memory_graph().store
        generation = old_generation + 1
        with self._projection_transaction(path, store) as conn:
            for rel_path, (page, _chunks, _text) in updates.items():
                replace_taxonomy_document(conn, rel_path, page)
            for rel_path in sorted(changed_paths):
                remove_chunk_suffix(conn, rel_path, prefixes.get(rel_path, 0))
                conn.execute("DELETE FROM documents WHERE path = ?", (rel_path,))

            conn.executemany(
                """INSERT INTO documents (
                    path, title, page_type, status, privacy, content_hash, updated_at,
                    valid_from, valid_until, supersedes, superseded_by, trust_zone
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                document_rows,
            )
            conn.executemany(
                """INSERT INTO chunks (
                    chunk_id, path, ordinal, heading, text, content_hash, embedding_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                chunk_rows,
            )
            conn.executemany(
                "INSERT INTO chunk_fts (chunk_id, title, heading, text) VALUES (?, ?, ?, ?)",
                fts_rows,
            )
            conn.executemany(
                "INSERT OR IGNORE INTO entities (entity_id, kind, canonical_name) VALUES (?, ?, ?)",
                [
                    (item["entity_id"], item["kind"], item["canonical_name"])
                    for item in sorted(entities.values(), key=lambda value: value["entity_id"])
                ],
            )
            conn.executemany(
                """INSERT OR IGNORE INTO entity_links (
                    link_id, entity_id, path, chunk_id, source, confidence
                ) VALUES (?, ?, ?, ?, ?, ?)""",
                entity_links,
            )
            conn.execute(
                "DELETE FROM entities WHERE entity_id NOT IN (SELECT entity_id FROM entity_links)"
            )
            reconcile_embeddings(conn)
            self._update_claim_graph(updates, store=store, conn=conn if store.path == path else None, resumes=resumes)
            conn.executemany(
                "INSERT OR REPLACE INTO index_metadata (key, value) VALUES (?, ?)",
                (("wiki_fingerprint", fingerprint), ("wiki_page_hashes", self.encode_manifest(page_hashes)),
                 ("index_generation", str(generation)), ("refresh_state", "ready")),
            )
            # The refresh receipt covers all chunks/links of the changed pages,
            # including equivalent rows retained from the previous projection.
            entity_count, link_count = conn.execute(
                "SELECT count(DISTINCT entity_id), count(*) FROM entity_links "
                "WHERE path IN (SELECT value FROM json_each(?)) AND source='chunk'",
                (json.dumps(sorted(changed_paths)),),
            ).fetchone()
        return {
            "documents": len(document_rows),
            "chunks": len(chunk_rows) + sum(prefixes.values()),
            "entities": entity_count,
            "entity_links": link_count,
            "memory_graph": {"pages": len(updates)},
            "generation": generation,
        }

    @contextmanager
    def _projection_transaction(self, path, store):
        if store.path != path:
            # A separate graph can commit first. Leave a durable recovery marker
            # until both stores are published, including across process death.
            self._set_refresh_state(path, "updating")
        try:
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("PRAGMA secure_delete = ON")
                if store.path == path:
                    store.ensure_schema_on(conn)  # executescript must precede BEGIN
                conn.execute("BEGIN IMMEDIATE")
                self.context.ensure_schema(conn)
                yield conn
        except (OSError, sqlite3.Error, ValueError):
            self._set_refresh_state(path, "updating")
            raise

    def finish_full_rebuild(self, page_texts: dict[str, str]) -> None:
        self._update_claim_graph(
            {
                rel_path: (None, [], text)
                for rel_path in self.retracted_paths(page_texts)
                for text in [page_texts[rel_path]]
            }
        )

    def _update_claim_graph(self, updates, *, store=None, conn=None, resumes=None):
        store = store or self.context.memory_graph().store
        pending = {}
        for path, (page, _chunks, text) in updates.items():
            if conn is not None and resumes and path in resumes and page is not None:
                if pending:
                    store.replace_pages_on(conn, pending)
                    pending.clear()
                if apply_reference_append(conn, store, path, text, resumes[path]):
                    continue
            pending[path] = extract_page_intelligence(path, text) if page is not None and text is not None else None
        if conn is None:
            store.replace_pages(pending)
        elif pending:
            store.replace_pages_on(conn, pending)

    @staticmethod
    def _set_refresh_state(database: Path, state: str) -> None:
        database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(database)) as conn, conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS index_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO index_metadata (key, value) VALUES (?, ?)",
                ("refresh_state", state),
            )
