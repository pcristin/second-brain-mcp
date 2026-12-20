"""Read-only vault linting under a caller-supplied source snapshot."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from .review_context import VaultLintContext
import re
from .memory_capture import SENSITIVE_RE


@dataclass(frozen=True)
class VaultLintService:
    context: VaultLintContext

    def lint_vault(self) -> list[dict[str, Any]]:
        with self.context.read_snapshot():
            return self.context.lint_snapshot()

    def lint_snapshot(self) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        pages = sorted((self.context.root / "wiki").rglob("*.md"))
        link_targets = self.context.wikilink_targets(pages)
        from .memory_paths import project_reference_targets
        project_targets = project_reference_targets(self.context.root, pages)
        inbound: dict[str, int] = {page.relative_to(self.context.root).as_posix(): 0 for page in pages}

        for page in pages:
            rel = page.relative_to(self.context.root).as_posix()
            text = page.read_text(encoding="utf-8", errors="replace")
            frontmatter = self.context.frontmatter(text)
            for target in project_targets.get(rel, []):
                inbound[target] += 1
            if frontmatter is None:
                issues.append({"code": "missing_frontmatter", "path": rel, "message": "page has no YAML frontmatter"})
                issues.append({"code": "missing_title", "path": rel, "message": "frontmatter missing title"})
            elif not frontmatter.get("title"):
                issues.append({"code": "missing_title", "path": rel, "message": "frontmatter missing title"})
            if frontmatter and frontmatter.get("privacy") == "public" and SENSITIVE_RE.search(text):
                issues.append({"code": "public_sensitive_marker", "path": rel, "message": "public page contains sensitive marker"})
            if frontmatter and frontmatter.get("type") == "source" and not self.context.source_has_reference(frontmatter, text):
                issues.append({"code": "source_missing_reference", "path": rel, "message": "source page missing source_ref"})

            lines = text.splitlines()
            for index, line in enumerate(lines):
                if line.startswith("## ") and (index + 1 == len(lines) or not lines[index + 1].strip()):
                    next_content = next((candidate for candidate in lines[index + 1 :] if candidate.strip()), "")
                    if not next_content or next_content.startswith("## "):
                        issues.append({"code": "empty_section", "path": rel, "line": index + 1, "message": line.strip()})
            for match in re.finditer(r"\[\[([^\]]+)\]\]", text):
                target = match.group(1).split("|", 1)[0].strip()
                resolved = link_targets.get(self.context.link_key(target))
                if resolved:
                    inbound[resolved] = inbound.get(resolved, 0) + 1
                else:
                    issues.append({"code": "broken_wikilink", "path": rel, "target": target, "message": "wikilink target not found"})

        for rel, count in sorted(inbound.items()):
            if count == 0 and not rel.endswith("index.md") and rel != "wiki/log.md":
                issues.append({"code": "orphan_page", "path": rel, "message": "page has no inbound wikilinks"})
        return issues


def source_has_reference(frontmatter: dict[str, Any], text: str) -> bool:
    if str(frontmatter.get("source_ref") or "").strip():
        return True
    if str(frontmatter.get("source_uri") or "").strip():
        return True
    sources = frontmatter.get("sources")
    if isinstance(sources, list):
        return any(str(source or "").strip() for source in sources)
    if str(sources or "").strip():
        return True
    return bool(re.search(r"(?m)^sources:\s*(?:\S.*|\n\s*-\s*\S)", text))
