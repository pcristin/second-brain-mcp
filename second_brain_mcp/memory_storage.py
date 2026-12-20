"""Filesystem storage primitives; callers own snapshot and mutation locks.

These helpers never acquire another file lock or advance source generation.
Canonical writers use MutationCoordinator or the recoverable operation engine.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Callable

from . import markdown, memory_paths, reviews
from .frontmatter import parse_frontmatter
from .memory_taxonomy import taxonomy_metadata
from .memory_capture import PAGE_TYPES


@dataclass(frozen=True)
class PathAccess:
    root: Path

    def safe_path(self, raw_path: str, must_exist: bool = True) -> Path:
        if not raw_path or raw_path.startswith("/"):
            raise ValueError("path must be relative")
        target = (self.root / raw_path).resolve()
        try:
            relative = target.relative_to(self.root).parts
        except ValueError as exc:
            raise ValueError("path is outside vault") from exc

        if len(relative) >= 2 and relative[0] == "raw" and relative[1] == "private":
            raise ValueError("raw/private is not exposed")
        if len(relative) >= 2 and relative[0] == "raw" and relative[1] == "memory-operations":
            raise ValueError("memory operation history is not exposed")
        if relative and relative[0] == ".git":
            raise ValueError(".git is not exposed")
        if must_exist and not target.is_file():
            raise ValueError("page does not exist")
        return target



def require_write(enabled: bool) -> None:
    if not enabled:
        raise ValueError("write tools are disabled; start server with --enable-write")


@dataclass(frozen=True)
class MetadataContext:
    safe_path: Callable[..., Path]
    frontmatter: Callable[[str], dict[str, Any] | None] = parse_frontmatter
    title: Callable[[list[str], Path], str] = markdown.title
    infer_page_type: Callable[[str], str] = memory_paths.infer_page_type
    parse_date_prefix: Callable[[str], str] = memory_paths.parse_date_prefix


@dataclass(frozen=True)
class PageMetadataService:
    context: MetadataContext

    def metadata(
        self,
        rel_path: str,
        *,
        text: str | None = None,
    ) -> dict[str, Any]:
        page = self.context.safe_path(rel_path)
        if text is None:
            text = page.read_text(encoding="utf-8", errors="replace")
        return self.from_page(rel_path, page, text, self.context.frontmatter(text) or {})

    def from_page(self, rel_path: str, page: Path, text: str, frontmatter: dict) -> dict[str, Any]:
        """Build metadata for a caller that has already validated and read this path."""
        title = frontmatter.get("title") or self.context.title(text.splitlines(), page)
        page_type = frontmatter.get("type") or self.context.infer_page_type(rel_path)
        status = frontmatter.get("status", "unknown")
        privacy = frontmatter.get("privacy", "personal")
        created = frontmatter.get("created") or self.context.parse_date_prefix(page.name)
        return {
            "path": rel_path,
            "title": title,
            "page_type": page_type,
            "status": status,
            "privacy": privacy,
            "created": created,
            **taxonomy_metadata(frontmatter),
            "valid_from": frontmatter.get("valid_from", ""),
            "valid_until": frontmatter.get("valid_until", ""),
            "supersedes": frontmatter.get("supersedes", ""),
            "superseded_by": frontmatter.get("superseded_by", ""),
        }



@dataclass(frozen=True)
class MarkdownStorageContext:
    root: Path
    wikilink: Callable[[str, str], str] = memory_paths.wikilink_for
    append_index_link: Callable[[Path, str, str], bool] | None = None


@dataclass(frozen=True)
class MarkdownStorageService:
    context: MarkdownStorageContext

    def append_log(self, operation: str, title: str, updated_paths: list[str]) -> str:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        log = self.context.root / "wiki" / "log.md"
        log.parent.mkdir(parents=True, exist_ok=True)
        if not log.exists():
            log.write_text("# Log\n", encoding="utf-8")
        updates = "\n".join(f"- Updated: `{path}`" for path in updated_paths)
        with log.open("a", encoding="utf-8") as handle:
            handle.write(
                "\n"
                f"## [{now}] {operation} | {title}\n\n"
                f"{updates}\n"
                "- Notes: saved through second-brain MCP.\n"
            )
        return log.relative_to(self.context.root).as_posix()


    def update_indexes(self, page_type: str, title: str, rel_path: str) -> list[str]:
        updated: list[str] = []
        wiki_index = self.context.root / "wiki" / "index.md"
        wiki_index.parent.mkdir(parents=True, exist_ok=True)
        if not wiki_index.exists():
            wiki_index.write_text("# Wiki Index\n", encoding="utf-8")
        if (self.context.append_index_link or self.append_index_link)(wiki_index, title, rel_path):
            updated.append(wiki_index.relative_to(self.context.root).as_posix())

        folder = PAGE_TYPES[page_type]
        if folder:
            folder_index = self.context.root / "wiki" / folder / "index.md"
            folder_index.parent.mkdir(parents=True, exist_ok=True)
            if not folder_index.exists():
                folder_index.write_text(f"# {folder.replace('-', ' ').title()}\n", encoding="utf-8")
            if (self.context.append_index_link or self.append_index_link)(folder_index, title, rel_path):
                updated.append(folder_index.relative_to(self.context.root).as_posix())
        return updated


    def append_index_link(self, index_path: Path, title: str, rel_path: str) -> bool:
        link = self.context.wikilink(rel_path, title)
        text = index_path.read_text(encoding="utf-8", errors="replace")
        if link in text:
            return False
        if "## Recent Memories" not in text:
            text = text.rstrip() + "\n\n## Recent Memories\n"
        text = text.rstrip() + f"\n- {link}\n"
        index_path.write_text(text, encoding="utf-8")
        return True



@dataclass(frozen=True)
class ReviewBlockStore:
    root: Path
    heading_title: Callable[[str], str] = reviews.review_heading_title

    def find(self, title: str, review_id: str = "") -> dict[str, Any]:
        inbox = self.root / "reviews" / "inbox.md"
        if not inbox.exists():
            raise ValueError("review inbox does not exist")
        text = inbox.read_text(encoding="utf-8")
        matches = list(re.finditer(r"^##\s+(.+)$", text, flags=re.MULTILINE))
        candidates = []
        for index, match in enumerate(matches):
            raw_heading = match.group(1).strip()
            heading = self.heading_title(raw_heading)
            if heading != title:
                continue
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            block_text = text[match.start() : end]
            block_review_id = reviews.review_id_for_block(raw_heading, block_text)
            candidates.append(
                {
                    "start": match.start(),
                    "end": end,
                    "text": block_text,
                    "review_id": block_review_id,
                    "status": reviews.review_status(block_text),
                }
            )
        if review_id:
            matching = [item for item in candidates if item["review_id"] == review_id]
            if not matching and candidates:
                raise ValueError("review id does not match title")
        else:
            matching = [item for item in candidates if item["status"] == "unresolved"]
            if len(matching) > 1:
                raise ValueError("review title is ambiguous; review_id is required")
        if matching and matching[0]["status"] == "unresolved":
            return matching[0]
        if candidates:
            raise ValueError("review item is not unresolved")
        raise ValueError("review item not found by exact title")
