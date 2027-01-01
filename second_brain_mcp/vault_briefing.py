"""Canonical, generation-pinned project briefing reads."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from .verification_context import VerificationContext

from .briefing_overview import allows_context
from .claim_extraction import extract_page_claims
from .frontmatter import parse_frontmatter
from .project_briefing import (
    briefing_document_paths,
    empty_result,
    normalize_briefing_request,
    project_scope_is_unique,
    resolve_project,
)
from .project_briefing_reviews import build_project_briefing
from .temporal_selection import (
    TRUSTED_SUPERSESSION_ZONES, frontmatter_path_list, normalize_path_list, select_current,
)
from .trust_policy import can_influence_default_recall, trust_zone_for_path


MAX_BRIEFING_DOCUMENTS = 10000
MAX_REVIEW_ITEMS = 10000
REVIEW_PAGE_SIZE = 100
MAX_REVIEW_PAGES = (MAX_REVIEW_ITEMS + REVIEW_PAGE_SIZE - 1) // REVIEW_PAGE_SIZE


def _document_source(path: str, raw: bytes) -> dict[str, Any] | None:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    metadata = parse_frontmatter(text) or {}
    zone = trust_zone_for_path(path, metadata)
    if not can_influence_default_recall(zone):
        return None
    title = str(metadata.get("title", "")).strip()
    if not title:
        for line in text.splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                break
    if not title:
        title = Path(path).stem
    return {
        "path": path,
        "raw": raw,
        "text": text,
        "metadata": metadata,
        "title": title,
        "scope": str(metadata.get("scope", "")).strip(),
        "trust_zone": str(zone),
    }


class BriefingService:
    """Canonical briefing reads with no write capability or Vault dependency."""

    def __init__(self, *, root: Path, verification: VerificationContext,
                 safe_path: Callable[[str], Path], list_reviews: Callable[..., dict]):
        self.root = root
        self.verification = verification
        self.safe_path = safe_path
        self.list_reviews = list_reviews

    def documents(self) -> tuple[int, list[dict[str, Any]], int, bool, list[str]]:
        sources: list[dict[str, Any]] = []
        warnings: list[str] = []
        wiki = self.root / "wiki"
        if not wiki.is_dir():
            with self.verification.read_snapshot() as generation:
                return generation, [], 0, False, ["wiki_directory_missing"]
        with self.verification.read_snapshot() as generation:
            paths = sorted(path for path in wiki.rglob("*.md") if not path.is_symlink())
            scanned_paths = paths[:MAX_BRIEFING_DOCUMENTS]
            truncated = len(paths) > MAX_BRIEFING_DOCUMENTS
            for path in scanned_paths:
                rel_path = path.relative_to(self.root).as_posix()
                try:
                    raw = self.safe_path(rel_path).read_bytes()
                except (OSError, ValueError):
                    warnings.append(f"document_unreadable:{rel_path}")
                    continue
                source = _document_source(rel_path, raw)
                if source is None:
                    warnings.append(f"document_excluded:{rel_path}")
                    continue
                sources.append(source)
        if truncated:
            warnings.append("document_scan_truncated")
        return generation, sources, len(scanned_paths), truncated, warnings

    @staticmethod
    def candidate(source: dict[str, Any], *, include_claims=True, dated_pages=frozenset()) -> dict[str, Any]:
        metadata = source["metadata"]
        text = source["text"].replace("\r\n", "\n")

        def links(field):
            raw = metadata.get(field)
            return normalize_path_list(raw) if raw else frontmatter_path_list(text, field)

        successors = links("superseded_by")
        structured = {}
        claims = extract_page_claims(source["path"], source["text"], metadata=metadata,
                                     structured_records=structured) if include_claims else ()
        records = [asdict(claim) for claim in claims]
        # The stored link describes today's page. The temporal selector applies
        # a dated transition at the requested instant, including historical reads.
        transition = metadata.get("valid_until") or any(
            (source["scope"], path) in dated_pages for path in successors)
        status = "retracted" if metadata.get("retracted_at") else metadata.get("status", "active").casefold()
        eligible = status in {"active", "current", "superseded"}
        for ordinal, record in enumerate(records):
            if record["status"] == "superseded" and transition:
                record["status"] = "current"
            if not eligible:
                record["status"] = status
            if ordinal in structured:
                record["source_span"], claim_status = structured[ordinal]
                if claim_status not in {"current", "active"}:
                    record["status"] = claim_status
        return {
            "path": str(source["path"]),
            "scope": str(source.get("scope", "")),
            "content": str(source["text"]),
            "title": str(source["title"]),
            "valid_from": str(metadata.get("valid_from", "")),
            "valid_until": str(metadata.get("valid_until", "")),
            "supersedes": links("supersedes"),
            "superseded_by": successors,
            "status": status,
            "can_supersede": eligible and metadata.get("review_required", "false").casefold() == "false",
            "trust_zone": str(source["trust_zone"]),
            "confidence": str(metadata.get("confidence", "medium")),
            "claims": records,
        }

    def review_pages(self, expected_generation: int) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        sources: dict[str, dict[str, Any]] = {}
        cursor = ""
        fingerprint = ""
        total = 0
        changed = False
        truncated = False
        warning = ""
        pages_read = 0
        while pages_read < MAX_REVIEW_PAGES:
            pages_read += 1
            try:
                with self.verification.read_snapshot() as generation:
                    page = self.list_reviews(
                        status="all",
                        limit=REVIEW_PAGE_SIZE,
                        cursor=cursor,
                        include_raw=not cursor,
                    )
            except (OSError, ValueError, RuntimeError):
                warning = "review_scan_unavailable"
                truncated = True
                break
            if generation != expected_generation:
                changed = True
                break
            status = str(page.get("status", ""))
            current_fingerprint = str(page.get("queue_fingerprint", ""))
            if status != "ok" or (fingerprint and current_fingerprint != fingerprint):
                changed = True
                break
            if not fingerprint:
                fingerprint = current_fingerprint
                total = int(page.get("total", 0))
                for path in ("reviews/inbox.md", "reviews/resolved.md"):
                    text = str(page.get(path.split("/")[-1].split(".")[0], ""))
                    sources[path] = {
                        "path": path,
                        "text": text,
                        "raw": text.encode("utf-8"),
                    }
            page_items = page.get("items", [])
            if isinstance(page_items, list):
                items.extend(item for item in page_items if isinstance(item, dict))
            if len(items) >= MAX_REVIEW_ITEMS:
                items = items[:MAX_REVIEW_ITEMS]
                truncated = bool(page.get("next_cursor")) or total > MAX_REVIEW_ITEMS
                break
            next_cursor = str(page.get("next_cursor", ""))
            if not next_cursor:
                break
            cursor = next_cursor
        else:
            truncated = True
        return {
            "items": items,
            "sources": sources,
            "scanned": len(items),
            "total": total,
            "fingerprint": fingerprint,
            "changed": changed,
            "truncated": truncated,
            "warning": warning,
        }

    def project_briefing(
        self,
        project: str,
        since: str = "",
        as_of: str = "",
        limit: int = 10,
        *,
        review_snapshot_hook: Callable[[int], dict] | None = None,
    ) -> dict[str, Any]:
        request = normalize_briefing_request(project, since, as_of, limit)
        retry_count = 0
        for attempt in range(2):
            generation, documents, document_count, document_truncated, document_warnings = self.documents()
            definitions = [
                item
                for item in documents
                if str(item.get("metadata", {}).get("type", "")).casefold() == "project"
            ]
            from .project_catalog import load_project_catalog, resolve_project_identity
            catalog = load_project_catalog(self.root)
            identity = resolve_project_identity(project, catalog)
            if identity['status'] == 'found':
                selected = next((d for d in documents if d['path'] == identity['project']['path']), None)
                choices, identity_warning = [], 'missing_project'
            elif identity['status'] == 'ambiguous':
                selected, choices, identity_warning = None, [
                    {'path':p['path'],'title':p['name'],'scope':p['scope']} for p in identity['candidates']
                ], 'ambiguous_project'
            else:
                selected, choices, identity_warning = resolve_project(project, definitions)
            coverage: dict[str, Any] = {
                "documents_scanned": document_count,
                "documents_in_scope": 0,
                "reviews_scanned": 0,
                "reviews_in_scope": 0,
                "reviews_excluded": 0,
                "review_total": 0,
                "review_queue_fingerprint": "",
                "truncated": document_truncated,
                "generation": generation,
                "retries": retry_count,
            }
            warnings = list(document_warnings)
            if selected is None:
                warnings.append(identity_warning)
                return empty_result(request, warnings=warnings, coverage=coverage, candidates=choices)

            selected_documents, selection_warnings = briefing_document_paths(selected, definitions, documents, catalog=catalog)
            warnings.extend(selection_warnings)
            if len(selected_documents) > MAX_BRIEFING_DOCUMENTS:
                selected_documents = selected_documents[:MAX_BRIEFING_DOCUMENTS]
                coverage["truncated"] = True
                warnings.append("project_document_scan_truncated")
            coverage["documents_in_scope"] = len(selected_documents)
            # Keep temporal edges and complete verification coverage even when
            # a page cannot safely supply display text or conflict warnings.
            hidden = {item["path"] for item in selected_documents if not allows_context(item)}
            if hidden:
                warnings.append("briefing_evidence_excluded")
                coverage["truncated"] = True
            # Protected records may already be approved verifier context.
            # They cannot supply project claims or direct conflict citations.
            hidden.update(item["path"] for item in selected_documents
                          if item["trust_zone"] not in TRUSTED_SUPERSESSION_ZONES)
            dated = {(item["scope"], item["path"]) for item in selected_documents
                     if item["metadata"].get("valid_from")}
            candidates = [self.candidate(item, include_claims=item["path"] not in hidden, dated_pages=dated)
                          for item in selected_documents]
            selection = select_current(candidates, as_of=request["as_of"], scope="")
            if hidden:
                selection["warnings"] = [w for w in selection["warnings"]
                                         if hidden.isdisjoint(w.split(":"))]

            review_snapshot = (review_snapshot_hook or self.review_pages)(generation)
            if review_snapshot["changed"] and attempt == 0:
                retry_count = 1
                continue
            partial_reviews = bool(review_snapshot["changed"])
            if partial_reviews:
                coverage["truncated"] = True
                warnings.append("review_snapshot_changed_twice")
            if review_snapshot["truncated"]:
                coverage["truncated"] = True
                warnings.append("review_scan_truncated")
            if review_snapshot["warning"]:
                warnings.append(review_snapshot["warning"])
            coverage["reviews_scanned"] = review_snapshot["scanned"]
            coverage["review_total"] = review_snapshot["total"]
            coverage["review_queue_fingerprint"] = review_snapshot["fingerprint"]
            coverage["retries"] = retry_count
            if document_truncated:
                coverage["truncated"] = True
            from .read_verification import enabled
            from . import task_store
            try:
                task_states = task_store.note_states_at(self.root, request["as_of"])
            except task_store.TaskStoreUnavailable:
                warnings.append("task_store_unavailable")
                task_states = None
            result = build_project_briefing(
                request,
                selected=selected,
                selected_documents=[item for item in selected_documents if item["path"] not in hidden],
                selection=selection,
                review_items=review_snapshot["items"],
                review_sources=review_snapshot["sources"],
                scope_is_unique=project_scope_is_unique(selected, definitions),
                generation=generation,
                coverage=coverage,
                warnings=warnings,
                partial_reviews=partial_reviews,
                include_recorded_candidates=enabled(self.verification),
                task_states=task_states,
            )
            if not result['evidence_overview']['items'] and not any(result[name] for name in ("current_decisions", "changes", "open_questions", "next_actions", "conflicts")):
                result["warnings"] = list(dict.fromkeys([*result["warnings"], "no_project_evidence"]))
            from .read_verification import enabled
            if enabled(self.verification):
                from .read_verification_views import verified_briefing
                result=verified_briefing(self.verification,result,'State, decisions and commitments for '+str(selected['path']),as_of,context_paths=[item['path'] for item in selected_documents],expected_generation=generation,request_limit=limit,since=since,evaluation_as_of=request["as_of"])
            from .briefing_overview import finalize_evidence_overview
            return finalize_evidence_overview(self.verification, result, generation, safe_path=self.safe_path)
        raise RuntimeError("project briefing snapshot retry did not terminate")
