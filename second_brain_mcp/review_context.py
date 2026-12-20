"""Explicit dependencies for review and lint services; no Vault object or attribute proxy."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, ContextManager


@dataclass(frozen=True)
class ReviewContext:
    after_commit: Callable[[], None]
    append_entry: Callable[[str, str, str], dict[str, str]]
    append_log: Callable[[str, str, list[str]], str]
    available_path: Callable[[Path], Path]
    canonical_mutation: Callable[[], ContextManager]
    clean_content: Callable[[str], str]
    clean_title: Callable[[str], str]
    commit: Callable[[list[str], str], dict[str, Any]]
    find_review_block: Callable[[str, str], dict[str, Any]]
    mutation: Callable[[], ContextManager]
    refresh_embeddings: Callable[[], dict[str, Any]]
    require_write: Callable[[], None]
    review_block_content: Callable[[str], str]
    review_provenance: Callable[[str], dict[str, Any]]
    root: Path
    save_memory: Callable[..., dict[str, Any]]
    slugify: Callable[[str], str]
    validate_enum: Callable[..., str]


@dataclass(frozen=True)
class ReviewReadContext:
    mutation: Callable[[], ContextManager]
    read_snapshot: Callable[[], ContextManager[int]]
    root: Path
    safe_path: Callable[..., Path]
    validate_enum: Callable[..., str]


@dataclass(frozen=True)
class VaultLintContext:
    frontmatter: Callable[[str], dict[str, Any] | None]
    link_key: Callable[[str], str]
    lint_snapshot: Callable[[], list[dict[str, Any]]]
    read_snapshot: Callable[[], ContextManager[int]]
    root: Path
    source_has_reference: Callable[[dict[str, Any], str], bool]
    wikilink_targets: Callable[[list[Path]], dict[str, str]]
