"""Bind current facade hooks to explicit review contexts."""
from __future__ import annotations

from typing import Any
from .review_context import ReviewContext, ReviewReadContext, VaultLintContext
from .review_service import ReviewService
from .review_reader import ReviewReader
from .vault_lint import VaultLintService, source_has_reference
from .mutation_embedding_refresh import refresh_after_committed_mutation


def review_service(vault):
    return ReviewService(ReviewContext(
        after_commit=lambda: refresh_after_committed_mutation(vault),
        append_entry=vault._append_review_entry,
        append_log=vault._append_log,
        available_path=vault._available_path,
        canonical_mutation=vault._canonical_mutation_lock,
        clean_content=vault._clean_content,
        clean_title=vault._clean_title,
        commit=vault._git_commit,
        find_review_block=vault._find_review_block,
        mutation=vault._mutation_lock,
        refresh_embeddings=vault._maybe_auto_reindex_embeddings,
        require_write=vault._require_write,
        review_block_content=vault._review_block_content,
        review_provenance=vault._review_provenance,
        root=vault.root,
        save_memory=vault.save_memory,
        slugify=vault._slugify,
        validate_enum=vault._validate_enum))


def review_reader_service(vault):
    return ReviewReader(ReviewReadContext(
        mutation=vault._mutation_lock,
        read_snapshot=vault._wiki_source_read_lock,
        root=vault.root,
        safe_path=vault._safe_path,
        validate_enum=vault._validate_enum))


def vault_lint_service(vault):
    return VaultLintService(VaultLintContext(
        frontmatter=vault._frontmatter,
        link_key=vault._link_key,
        lint_snapshot=vault._lint_vault_snapshot,
        read_snapshot=vault._wiki_source_read_lock,
        root=vault.root,
        source_has_reference=vault._source_has_reference,
        wikilink_targets=vault._wikilink_targets))


def _ensure_operations_recovered(self):
    return self.mutations.ensure_recovered()


def _append_review_entry(self, title: str, content: str, privacy: str) -> dict[str, str]:
    return review_service(self).append_entry(title, content, privacy)


def append_review(self, title: str, content: str, privacy: str = "personal") -> dict[str, Any]:
    return review_service(self).append_review(title, content, privacy)


def resolve_review(
    self,
    title: str,
    resolution: str,
    resolved_by: str = "second-brain-mcp",
    review_id: str = "",
    expected_review_sha256: str = "",
) -> dict[str, Any]:
    return review_service(self).resolve_review(title, resolution, resolved_by, review_id, expected_review_sha256)


def promote_review_to_memory(
    self,
    title: str,
    page_type: str = "query",
    content: str = "",
    privacy: str = "personal",
    status: str = "active",
    confidence: str = "medium",
    review_id: str = "",
) -> dict[str, Any]:
    return review_service(self).promote_review_to_memory(title, page_type, content, privacy, status, confidence, review_id)


def lint_vault(self) -> list[dict[str, Any]]:
    return vault_lint_service(self).lint_vault()


def _lint_vault_snapshot(self) -> list[dict[str, Any]]:
    return vault_lint_service(self).lint_snapshot()


def _source_has_reference(frontmatter: dict[str, Any], text: str) -> bool:
    return source_has_reference(frontmatter, text)


def list_reviews(
    self,
    review_id: str = "",
    status: str = "unresolved",
    limit: int = 20,
    include_raw: bool = False,
    cursor: str = "",
) -> dict[str, Any]:
    return review_reader_service(self).list_reviews(review_id, status, limit, include_raw, cursor)
