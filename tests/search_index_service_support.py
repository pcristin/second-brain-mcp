"""Construct index services from real components without a Vault instance."""
from second_brain_mcp.index_context import IndexManagementContext, IndexRebuildContext
from second_brain_mcp.index_management import IndexManagementService
from second_brain_mcp.vault_retrieval_index import IndexRebuildService
from second_brain_mcp.retrieval_refresh_context import RefreshContext
from second_brain_mcp.vault_refresh import RetrievalPageRefresher
from second_brain_mcp.mutation_coordinator import MutationCoordinator
from second_brain_mcp.retrieval_schema import RetrievalSchema as Schema
from second_brain_mcp.chunking_service import ChunkingService
from second_brain_mcp import retrieval_signals as signals
from second_brain_mcp import markdown, memory_paths, retrieval
from second_brain_mcp.frontmatter import parse_frontmatter, strip_frontmatter
from second_brain_mcp.memory_graph import MemoryGraph


def standalone_index(root):
    locks = MutationCoordinator(root)
    database = root / '.second-brain-cache/retrieval.sqlite3'
    graph = lambda: MemoryGraph(root, database)
    refresher = RetrievalPageRefresher(RefreshContext(
        root=root, frontmatter=parse_frontmatter, title=markdown.title,
        strip_frontmatter=strip_frontmatter, infer_page_type=memory_paths.infer_page_type,
        first_snippet=markdown.first_snippet, append_chunks=ChunkingService().append,
        fts_text=retrieval.chunk_fts_text, extract_entities=signals.extract_entities,
        entity_id=signals.entity_id, ensure_schema=Schema.ensure,
        memory_graph=graph))
    rebuilder = IndexRebuildService(IndexRebuildContext(
        database_path=database, refresher=refresher, ensure_schema=Schema.ensure,
        fts_text=retrieval.chunk_fts_text, extract_entities=signals.extract_entities,
        entity_id=signals.entity_id, memory_graph=graph))
    service = IndexManagementService(IndexManagementContext(
        root=root, database_path=database, read_snapshot=locks.read_snapshot,
        mutation=locks.mutation, thread_lock=locks.thread_lock, read_index=locks.read_index,
        ensure_schema=Schema.ensure, refresher=refresher,
        index_generation=lambda: service.generation(), fingerprint=lambda *a: service.fingerprint(*a),
        rebuild_snapshot=rebuilder.rebuild_snapshot, rebuild_index=lambda **kw: service.rebuild(**kw),
        refresh_changed=lambda *a: service.refresh_changed(*a)))
    return service
