"""Legacy page selection/chunk assembly with explicit parsing dependencies."""
from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Any, Callable
from .chunking_service import ChunkingService
from .memory_taxonomy import taxonomy_metadata, taxonomy_search_text
from .trust_policy import can_influence_default_recall, trust_zone_for_path


@dataclass(frozen=True)
class RetrievalPageContext:
    root: Path
    frontmatter: Callable[[str], dict | None]
    title: Callable[[list[str], Path], str]
    strip_frontmatter: Callable[[str], str]
    first_snippet: Callable[[str], str]
    infer_page_type: Callable[[str], str]
    wiki_pages: Callable[[], list[dict]] | None = None
    retrieval_pages: Callable[[], list[dict]] | None = None
    append_chunks: Callable[..., int] | None = None


@dataclass(frozen=True)
class RetrievalPageService:
    context: RetrievalPageContext

    def wiki_pages(self) -> list[dict[str, Any]]:
        pages = []
        for page in sorted((self.context.root / "wiki").rglob("*.md")):
            text = page.read_text(encoding="utf-8", errors="replace")
            rel = page.relative_to(self.context.root).as_posix()
            frontmatter = self.context.frontmatter(text) or {}
            trust_zone = trust_zone_for_path(rel, frontmatter)
            if not can_influence_default_recall(trust_zone):
                continue
            title = self.context.title(text.splitlines(), page)
            body = self.context.strip_frontmatter(text)
            taxonomy_text = taxonomy_search_text(frontmatter)
            content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
            snippet = self.context.first_snippet(body)
            pages.append(
                {
                    "path": rel,
                    "title": title,
                    "page_type": frontmatter.get("type") or self.context.infer_page_type(rel),
                    "status": frontmatter.get("status", "unknown"),
                    "scope": frontmatter.get("scope", "global"),
                    "retracted_at": frontmatter.get("retracted_at", ""),
                    "privacy": frontmatter.get("privacy", "personal"),
                    **taxonomy_metadata(frontmatter),
                    "valid_from": frontmatter.get("valid_from", ""),
                    "valid_until": frontmatter.get("valid_until", ""),
                    "supersedes": frontmatter.get("supersedes", ""),
                    "superseded_by": frontmatter.get("superseded_by", ""),
                    "trust_zone": trust_zone.value,
                    "snippet": snippet,
                    "content_hash": content_hash,
                    "embedding_text": f"{title}\n{body[:4000]}" + (f"\n{taxonomy_text}" if taxonomy_text else ""),
                }
            )
        return pages


    def raw_source_pages(self) -> list[dict[str, Any]]:
        pages = []
        raw_sources = self.context.root / "raw" / "sources"
        if not raw_sources.exists():
            return pages
        for page in sorted(raw_sources.rglob("*.md")):
            text = page.read_text(encoding="utf-8", errors="replace")
            rel = page.relative_to(self.context.root).as_posix()
            frontmatter = self.context.frontmatter(text) or {}
            privacy = frontmatter.get("privacy", "personal")
            if privacy == "sensitive":
                continue
            title = self.context.title(text.splitlines(), page)
            body = self.context.strip_frontmatter(text)
            taxonomy_text = taxonomy_search_text(frontmatter)
            content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
            snippet = self.context.first_snippet(body)
            pages.append(
                {
                    "path": rel,
                    "title": title,
                    "page_type": "source",
                    "status": frontmatter.get("status", "active"),
                    "privacy": privacy,
                    **taxonomy_metadata(frontmatter),
                    "valid_from": frontmatter.get("valid_from", ""),
                    "valid_until": frontmatter.get("valid_until", ""),
                    "supersedes": frontmatter.get("supersedes", ""),
                    "superseded_by": frontmatter.get("superseded_by", ""),
                    "snippet": snippet,
                    "content_hash": content_hash,
                    "embedding_text": f"{title}\n{body[:4000]}" + (f"\n{taxonomy_text}" if taxonomy_text else ""),
                }
            )
        return pages


    def retrieval_pages(self) -> list[dict[str, Any]]:
        return (self.context.wiki_pages or self.wiki_pages)()


    def chunks(self) -> list[dict[str, Any]]:
        chunks: list[dict[str, Any]] = []
        for page in (self.context.retrieval_pages or self.retrieval_pages)():
            page_text = (self.context.root / page["path"]).read_text(encoding="utf-8", errors="replace")
            body = self.context.strip_frontmatter(page_text)
            ordinal = 0
            current_heading = page["title"]
            current_lines: list[str] = []
            identity_counts: dict[tuple[str, str], int] = {}
            for line in body.splitlines():
                if line.startswith("#"):
                    if "\n".join(current_lines).strip():
                        ordinal = (self.context.append_chunks or ChunkingService().append)(
                            chunks,
                            page,
                            ordinal,
                            current_heading,
                            "\n".join(current_lines),
                            identity_counts,
                        )
                    current_lines = []
                    current_heading = line.lstrip("#").strip() or page["title"]
                    continue
                current_lines.append(line)
            if "\n".join(current_lines).strip():
                (self.context.append_chunks or ChunkingService().append)(
                    chunks,
                    page,
                    ordinal,
                    current_heading,
                    "\n".join(current_lines),
                    identity_counts,
                )
        return [chunk for chunk in chunks if chunk["text"].strip()]
