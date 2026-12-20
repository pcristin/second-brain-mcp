"""Construct explicit index dependencies at the legacy Vault facade only."""
from .index_context import IndexManagementContext, IndexRebuildContext
from .index_management import IndexManagementService
from .retrieval_refresh_context import RefreshContext
from .vault_refresh import RetrievalPageRefresher
from .vault_retrieval_index import IndexRebuildService


def page_refresher(vault):
    return RetrievalPageRefresher(RefreshContext(
        root=vault.root, frontmatter=vault._frontmatter, title=vault._title,
        strip_frontmatter=vault._strip_frontmatter, infer_page_type=vault._infer_page_type,
        first_snippet=vault._first_snippet, append_chunks=vault._append_retrieval_chunks,
        fts_text=vault._chunk_fts_text, extract_entities=vault._extract_entities,
        entity_id=vault._entity_id, ensure_schema=vault._ensure_retrieval_schema,
        memory_graph=vault._memory_graph))


def index_rebuild_service(vault):
    return IndexRebuildService(IndexRebuildContext(
        database_path=vault._retrieval_db_path(), refresher=page_refresher(vault),
        ensure_schema=vault._ensure_retrieval_schema, fts_text=vault._chunk_fts_text,
        extract_entities=vault._extract_entities, entity_id=vault._entity_id,
        memory_graph=vault._memory_graph))


def index_management_service(vault):
    return IndexManagementService(IndexManagementContext(
        root=vault.root, database_path=vault._retrieval_db_path(),
        read_snapshot=vault._wiki_source_read_lock, mutation=vault._mutation_lock,
        thread_lock=vault._mutation_thread_lock, read_index=vault.mutations.read_index,
        ensure_schema=vault._ensure_retrieval_schema, refresher=page_refresher(vault),
        index_generation=vault._retrieval_index_generation, fingerprint=vault._wiki_fingerprint,
        rebuild_snapshot=vault._rebuild_retrieval_index, rebuild_index=vault.rebuild_retrieval_index,
        refresh_changed=vault._refresh_changed_retrieval_pages))
