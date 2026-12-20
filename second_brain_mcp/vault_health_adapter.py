"""Bind health subsystem dependencies at the legacy facade boundary."""
from pathlib import Path
import sqlite3
from typing import Any
from . import ops_status
from .metrics_report import read_metrics
from .health_context import HealthReportContext
from .health_probes import IndexHealthContext, IndexHealthService
from .embedding_health import EmbeddingHealthContext, EmbeddingHealthService
from .backup_health import BackupHealthContext, BackupHealthService
from .health_report import health_status as compose_health
from .triage_health import triage_health
from .private_backup_health import attach_private_backup
from .backup_delivery_health import offhost_backup_health
from .connector_health import connector_event_health
from .capabilities import capability_status


def index_health(vault):
    return IndexHealthService(IndexHealthContext(
        database_path=vault._retrieval_db_path(), lineage=vault._embedding_lineage,
        ensure_schema=vault._ensure_retrieval_schema, is_fresh=vault._retrieval_index_is_fresh))


def embedding_health(vault):
    return EmbeddingHealthService(EmbeddingHealthContext(
        provider_enabled=vault.openai_enabled, has_client=vault.openai_client is not None,
        auto_mode=vault._auto_embedding_mode, auto_limit=vault._auto_embedding_limit,
        auto_sync=vault._auto_embedding_sync_enabled, coverage=vault._embedding_coverage,
        lineage=vault._embedding_lineage, worker_status=vault._embedding_worker_status,
        model=vault._embedding_model, dimensions=vault._embedding_dimensions,
        queue_status=vault._embedding_queue_status))


def backup_health(vault):
    return BackupHealthService(BackupHealthContext(vault.root, vault._backup_dir, vault._backup_manifest))


def combined_backup(vault):
    result = attach_private_backup(vault.root, vault._backup_health_status())
    result['offhost'] = offhost_backup_health()
    return result


def report_context(vault):
    return HealthReportContext(
        write_enabled=vault.write_enabled, provider_enabled=vault.openai_enabled,
        triage=lambda: triage_health(vault.root, vault.triage_config),
        embedding=vault.embedding_status, retrieval=vault._retrieval_health_status,
        metrics=vault.metrics_status, backup=lambda: combined_backup(vault),
        connector=lambda: connector_event_health(vault.root),
        lifecycle=lambda: vault._memory_lifecycle().status(),
        candidate_limit=vault._rerank_candidate_limit, rerank_enabled=vault._rerank_enabled,
        recent_errors=vault._recent_operational_errors, capabilities=lambda: capability_status(vault))

def _auto_reindex_disabled_reason(mode: str, enqueue_enabled: bool, worker_status: dict[str, Any]) -> str:
    return ops_status.auto_reindex_disabled_reason(mode, enqueue_enabled, worker_status)

def _embedding_worker_status(self) -> dict[str, Any]:
    return ops_status.embedding_worker_status()

def _embedding_worker_summary(active: dict[str, str | bool], enabled: dict[str, str | bool]) -> str:
    return ops_status.embedding_worker_summary(active, enabled)

def _systemctl_state(command: str, unit: str) -> dict[str, str | bool]:
    return ops_status.systemctl_state(command, unit)

def _embedding_coverage(self) -> dict[str, int]:
    return index_health(self).coverage()

def embedding_status(self) -> dict[str, Any]:
    return embedding_health(self).status()

def metrics_status(self) -> dict[str, Any]:
    return read_metrics(self.root)

def health_status(self) -> dict[str, Any]:
    return compose_health(report_context(self))

def _backup_health_status(self) -> dict[str, Any]:
    return backup_health(self).status()

def _backup_dir(self) -> Path | None:
    return backup_health(self).directory()

def _backup_manifest(archive: Path) -> dict[str, Any]:
    return BackupHealthService.manifest(archive)

def _retrieval_health_status(self) -> dict[str, Any]:
    return index_health(self).retrieval()

def _recent_operational_errors(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if 'recent_errors' in metrics:
        return metrics['recent_errors']
    errors = []
    for event in metrics.get('recent_events', []):
        is_error = event.get('ok') is False
        status = event.get('status')
        if isinstance(status, int):
            is_error = is_error or status >= 400
        elif isinstance(status, str) and status.isdigit():
            is_error = is_error or int(status) >= 400
        if not is_error:
            continue
        errors.append({key: event.get(key) for key in ('ts', 'event', 'tool', 'method', 'path', 'status', 'error') if key in event})
    return errors
