"""Compose real capture/review storage services without the Vault facade."""
from dataclasses import fields
from functools import partial
from pathlib import Path
import subprocess
import tempfile
import unittest


class CaptureReviewServicesCase(unittest.TestCase):
    def setUp(self):
        from second_brain_mcp import capture_contexts as cc, review_context as rc
        from second_brain_mcp import markdown, memory_paths, memory_validation as validation, reviews
        from second_brain_mcp.capture_entry import CaptureEntryService
        from second_brain_mcp.capture_evidence import CaptureEvidenceContext, CaptureEvidenceService
        from second_brain_mcp.memory_save import MemorySaveService, MemoryAppendService
        from second_brain_mcp.source_ingestion import SourceIngestionService
        from second_brain_mcp.capture_drafting import CaptureDraftService
        from second_brain_mcp.capture_candidates import CaptureCandidateService, is_active_canonical_page
        from second_brain_mcp.capture_routing import CaptureRoutingService
        from second_brain_mcp.review_service import ReviewService
        from second_brain_mcp.review_reader import ReviewReader
        from second_brain_mcp.vault_lint import VaultLintService, source_has_reference
        from second_brain_mcp.memory_storage import (
            PathAccess, MetadataContext, PageMetadataService, MarkdownStorageContext,
            MarkdownStorageService, ReviewBlockStore, require_write,
        )
        from second_brain_mcp.memory_commit import SaveEventContext, CommitContext, GitCommitService, MemoryCommitService
        from second_brain_mcp.capture_persistence import CapturePersistenceContext
        from second_brain_mcp.source_projection import SourceProjectionContext
        from second_brain_mcp.frontmatter import parse_frontmatter, yaml_scalar
        from second_brain_mcp.memory_capture import capture_review_content
        from second_brain_mcp.mutation_coordinator import MutationCoordinator
        from second_brain_mcp.memory_graph import MemoryGraph
        from second_brain_mcp.triage_config import TriageConfig
        temporary = tempfile.TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.git('init', '-q', '--initial-branch=main')
        self.git('config', 'user.name', 'Test'); self.git('config', 'user.email', 'test@example.invalid')
        self.write('wiki/index.md', '# Wiki Index\n'); self.write('wiki/log.md', '# Log\n')
        self.git('add', 'wiki'); self.git('commit', '-qm', 'seed')
        self.locks = MutationCoordinator(self.root)
        self.provider = object(); self.write_enabled = True; self.refreshes = []
        storage = MarkdownStorageService(MarkdownStorageContext(self.root))
        path_access = PathAccess(self.root)
        metadata = PageMetadataService(MetadataContext(path_access.safe_path))
        events = SaveEventContext(self.root, TriageConfig(enabled=True))
        commit = MemoryCommitService(CommitContext(self.root, events.triage_config, GitCommitService(self.root).commit))
        persistence = CapturePersistenceContext(self.root, memory_paths.wikilink_for, commit.commit, events)
        projection = SourceProjectionContext(
            self.root, memory_paths.slugify, memory_paths.available_path,
            yaml_scalar, markdown.extract_facts, storage.append_index_link)
        self.ports = dict(
            root=self.root, require_write=lambda: require_write(self.write_enabled),
            require_provider=lambda: None, client=lambda: self.provider,
            canonical_mutation=self.locks.canonical_mutation, mutation=self.locks.mutation,
            prepare_snapshot=self.locks.read_snapshot, read_snapshot=self.locks.read_snapshot, safe_path=path_access.safe_path,
            clean_title=validation.clean_title, clean_content=validation.clean_content,
            clean_metadata=validation.clean_metadata_value, clean_sources=validation.clean_sources,
            validate_enum=validation.validate_enum, slugify=memory_paths.slugify,
            available_path=memory_paths.available_path, yaml_scalar=yaml_scalar,
            update_indexes=storage.update_indexes, append_log=storage.append_log,
            append_index_link=storage.append_index_link, commit=commit.commit,
            refresh_embeddings=self.refresh, after_commit=self.refresh,
            persistence=persistence, projection=projection, workflow_enabled=lambda: True,
            find_review_block=ReviewBlockStore(self.root).find,
            review_provenance=reviews.review_provenance, review_block_content=reviews.review_block_content,
            append_entry=lambda *a, **kw: self.review.append_entry(*a, **kw),
            save_memory=lambda *a, **kw: self.save.save_memory(*a, **kw),
            append_review=lambda *a, **kw: self.review.append_review(*a, **kw),
            draft=lambda *a, **kw: self.drafting.draft_memory_with_retry(*a, **kw),
            normalize_draft=lambda *a, **kw: self.drafting.normalize_memory_draft(*a, **kw),
            route_review=lambda *a, **kw: self.routing.route_capture_to_review(*a, **kw),
            duplicates=lambda *a, **kw: self.candidates.duplicate_candidates(*a, **kw),
            contradictions=lambda *a, **kw: self.candidates.contradiction_candidates(*a, **kw),
            append_update=lambda *a, **kw: self.append.append_memory_update(*a, **kw),
            route_concept_drafts=lambda *a, **kw: self.drafting.route_concept_drafts(*a, **kw),
            capture_review_content=capture_review_content, extract_facts=markdown.extract_facts,
            normalize_status=validation.normalize_status, normalize_confidence=validation.normalize_confidence,
            stored_conflicts=MemoryGraph(self.root, self.root / '.second-brain-cache/retrieval.sqlite3').store.contradiction_candidates,
            wiki_embedding_pages=lambda: [], is_active=is_active_canonical_page,
            search_wiki=lambda query: [], page_metadata=metadata.metadata,
            wikilink_targets=partial(memory_paths.wikilink_targets, self.root),
            frontmatter=parse_frontmatter, source_has_reference=source_has_reference,
            warm_save_catalog=None,
            link_key=memory_paths.link_key, lint_snapshot=lambda: self.lint.lint_snapshot(),
        )
        self.save = MemorySaveService(self.context(cc.MemorySaveContext))
        self.append = MemoryAppendService(self.context(cc.MemoryAppendContext))
        self.ingest = SourceIngestionService(self.context(cc.SourceIngestionContext))
        self.drafting = CaptureDraftService(self.context(cc.CaptureDraftContext))
        self.candidates = CaptureCandidateService(self.context(cc.CaptureCandidateContext))
        self.routing = CaptureRoutingService(self.context(cc.CaptureRoutingContext))
        self.evidence = CaptureEvidenceService(self.context(CaptureEvidenceContext))
        self.ports['preserve_source'] = self.evidence.preserve
        from types import SimpleNamespace
        from second_brain_mcp.capture_recording import record_capture
        recording = SimpleNamespace(root=self.root,triage_config=events.triage_config,
                                    _canonical_mutation_lock=self.locks.canonical_mutation)
        self.ports['record_source'] = lambda **kwargs: record_capture(recording,**kwargs)
        self.capture = CaptureEntryService(self.context(cc.CaptureEntryContext))
        self.review = ReviewService(self.context(rc.ReviewContext))
        self.reader = ReviewReader(self.context(rc.ReviewReadContext))
        self.lint = VaultLintService(self.context(rc.VaultLintContext))

    def context(self, cls):
        return cls(**{field.name: self.ports[field.name] for field in fields(cls)})

    def refresh(self):
        self.refreshes.append(self.git('rev-parse', 'HEAD'))
        return {'ok': True, 'queued': True}

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, stderr=subprocess.PIPE).decode().strip()

    def write(self, path, text):
        p = self.root / path; p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text); return p

    def contents(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes()
                for folder in ('wiki', 'reviews', 'raw') for p in (self.root / folder).rglob('*') if p.is_file()}
