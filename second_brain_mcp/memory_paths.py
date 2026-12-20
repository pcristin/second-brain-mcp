"""Pure path and wiki-link helpers for memory pages."""

from __future__ import annotations

from pathlib import Path
import re

from .memory_capture import PAGE_TYPES
from .markdown import title


def wikilink_for(rel_path: str, title: str) -> str:
    target = rel_path.removeprefix("wiki/").removesuffix(".md")
    return f"[[{target}|{title}]]"


def infer_page_type(rel_path: str) -> str:
    parts = Path(rel_path).parts
    if len(parts) >= 2 and parts[0] == "wiki":
        folder = parts[1]
        for page_type, mapped_folder in PAGE_TYPES.items():
            if mapped_folder == folder:
                return page_type
    return "overview"


def parse_date_prefix(name: str) -> str:
    match = re.match(r"^(\d{4}-\d{2}-\d{2})-", name)
    return match.group(1) if match else ""


def link_key(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().lower())


def wikilink_targets(root: Path, pages: list[Path]) -> dict[str, str]:
    targets: dict[str, str] = {}
    for page in pages:
        rel = page.relative_to(root).as_posix()
        wiki_rel = rel.removeprefix("wiki/").removesuffix(".md")
        page_title = title(page.read_text(encoding="utf-8", errors="replace").splitlines(), page)
        for value in {wiki_rel, wiki_rel + ".md", rel, rel.removesuffix(".md"), page.stem, page_title}:
            targets[link_key(value)] = rel
    return targets


def slugify(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug[:80] or "memory"


def available_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    for index in range(2, 1000):
        candidate = path.with_name(f"{stem}-{index}{suffix}")
        if not candidate.exists():
            return candidate
    raise ValueError("could not allocate unique page path")


def project_reference_targets(root: Path, pages: list[Path]) -> dict[str, list[str]]:
    """Resolve typed project IDs as inbound links only when definitions are unique."""
    from .frontmatter import parse_frontmatter
    from .project_catalog import page_memberships
    metadata={p.relative_to(root).as_posix():parse_frontmatter(p.read_text()) or {} for p in pages}
    definitions: dict[str, list[str]]={}
    for path,meta in metadata.items():
        if meta.get('entity_kind')=='project_definition' and meta.get('project_id'):
            definitions.setdefault(meta['project_id'],[]).append(path)
    return {path:[definitions[m['project_id']][0] for m in page_memberships(meta)
                  if len(definitions.get(m['project_id'],[]))==1] for path,meta in metadata.items()}
