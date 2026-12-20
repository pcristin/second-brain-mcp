"""Vault storage, Markdown memory pages, retrieval, capture, and audit behavior."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import inspect
import json
import os
import re
import sqlite3
import subprocess
import tarfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .audit import AUDIT_LOG_REL, audit_paths, write_audit_record
from . import answer_context as answer_helpers
from .retrieval_signals import ENTITY_PATTERNS
from . import embedding_queue
from . import markdown
from . import memory_paths
from . import memory_validation
from .capture_service import CapturePorts, capture_memory as coordinate_capture_memory
from .embeddings import OpenAIHttpClient
from .embedding_lineage import (
    LEGACY_PROVIDER,
    LEGACY_SPACE_ID,
    EmbeddingLineage,
    resolve_embedding_lineage,
)
from .frontmatter import parse_frontmatter, strip_frontmatter, yaml_scalar, yaml_unquote
from .memory_capture import (
    CLAIM_RE,
    CONFIDENCE_LEVELS,
    PAGE_TYPES,
    SENSITIVE_RE,
    STATUSES,
    CaptureRequest,
    SourceReferences,
    capture_review_content,
    capture_routing_reasons,
    claim_values_conflict,
    contradiction_candidates_from_pages,
    duplicate_candidates_from_results,
    duplicate_search_query,
    extract_simple_claims,
    memory_body,
    normalize_claim_part,
    normalize_claim_relation,
    normalize_memory_draft,
    review_routing_result,
)
from .metrics import metrics_status, record_metric
from .memory_graph import MemoryGraph
from .memory_lifecycle import MemoryLifecycle
from .trust_policy import (
    TrustZone,
    can_influence_default_recall,
    retention_for_memory,
    trust_zone_for_path,
    validate_trust_override,
)
from . import ops_status
from .query_cache import QueryEmbeddingCache
from .reranker import RerankedItems, RerankResult, run_reranker
from .recall_policy import (
    BALANCED_HARD_DEADLINE_SECONDS,
    DEFAULT_BALANCED_TARGET_SECONDS,
    DEFAULT_RERANK_CANDIDATE_CAP,
    DEFAULT_RERANK_MINIMUM_BUDGET_SECONDS,
    DEFAULT_RERANK_STAGE_CAP_SECONDS,
)
from .recall_service import (
    RecallPorts,
    RecallRequest,
    recall_context as coordinate_recall_context,
)
from .retrieval import (
    HISTORICAL_CONTEXT_TERMS,
    META_CONTEXT_TERMS,
    META_PAGE_TERMS,
    RETRIEVAL_CHUNK_ID_VERSION,
    SEARCH_STOPWORDS,
    apply_lifecycle_rank,
    apply_status_rank,
    apply_term_coverage_rank,
    build_retrieval_chunk,
    chunk_fts_text,
    clean_retrieval_chunk_text,
    combined_ranked_results,
    cosine_similarity,
    embedding_cache_key,
    embedding_from_blob,
    embedding_to_blob,
    fts_query,
    has_lifecycle_metadata,
    is_meta_context_page,
    lifecycle_state,
    parse_lifecycle_date,
    query_requests_historical_context,
    query_requests_meta_context,
    query_requests_status_context,
    reciprocal_rank_fusion,
    search_terms,
    vector_norm,
)
from . import reviews


SERVER_NAME = "second-brain-mcp"
SERVER_VERSION = "0.9.0"
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-large"
LOCAL_EMBEDDING_MODEL = "second-brain-local-hash-v1"
DEFAULT_EMBEDDING_DIMENSIONS = 1536
DEFAULT_RERANK_MODEL = "gpt-5.4-mini"
DEFAULT_RERANK_FALLBACK_MODEL = "gpt-5.4-nano"
DEFAULT_RERANK_LIMIT = DEFAULT_RERANK_CANDIDATE_CAP
EMBEDDING_CACHE_REL = ".second-brain-cache/embeddings.sqlite3"
RETRIEVAL_DB_REL = ".second-brain-cache/retrieval.sqlite3"
from .memory_taxonomy import TAXONOMY_VERSION
RETRIEVAL_POLICY_VERSION = "5-" + TAXONOMY_VERSION
AUTO_EMBEDDINGS_ENV = "SECOND_BRAIN_AUTO_EMBEDDINGS"
AUTO_EMBEDDING_LIMIT_ENV = "SECOND_BRAIN_AUTO_EMBEDDING_LIMIT"
AUTO_EMBEDDING_SYNC_ENV = "SECOND_BRAIN_AUTO_EMBEDDING_SYNC"
BACKUP_DIR_ENV = "SECOND_BRAIN_BACKUP_DIR"
DEFAULT_AUTO_EMBEDDING_LIMIT = 8
MAX_AUTO_EMBEDDING_LIMIT = 100
MAX_RETRIEVAL_CHUNK_TEXT_CHARS = 5000
MAX_RETRIEVAL_CHUNK_ESTIMATED_TOKENS = 6800
BACKUP_FORMAT_VERSION = 1
PRIVACY_LEVELS = {"public", "personal", "sensitive"}
SENSITIVE_ASSIGNMENT_RE = memory_validation.SENSITIVE_ASSIGNMENT_RE
SENSITIVE_PRIVATE_KEY_RE = memory_validation.SENSITIVE_PRIVATE_KEY_RE
SENSITIVE_TOKEN_RE = memory_validation.SENSITIVE_TOKEN_RE



__all__ = [name for name in globals() if not name.startswith("__")]
