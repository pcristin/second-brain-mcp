"""Bind Vault compatibility hooks to explicit connector services."""
from typing import Any
from .connector_event_context import ConnectorEventContext, ConnectorReadContext
from .connector_event_service import ConnectorEventService
from .connector_event_reader import ConnectorEventReader
from .connector_event_receipts import event_result, replay_result
from .connector_projection_integrity import ConnectorProjectionContext
from .vault_capture_adapter import projection_context


def connector_service(vault):
    projection = projection_context(vault)
    return ConnectorEventService(ConnectorEventContext(
        root=vault.root, require_write=vault._require_write,
        canonical_mutation=vault._canonical_mutation_lock, clean_title=vault._clean_title,
        projection=projection,
        integrity=ConnectorProjectionContext(vault.root, vault._strip_frontmatter, projection),
        append_log=vault._append_log, commit=vault._git_commit,
        refresh_embeddings=vault._maybe_auto_reindex_embeddings,
        event_result=vault._connector_event_result, replay_result=vault._replay_result,
        quarantine=vault._quarantine_connector_event, find_quarantine=vault._find_connector_quarantine))


def reader_service(vault):
    return ConnectorEventReader(ConnectorReadContext(vault.root, vault._find_connector_quarantine))


def ingest_connector_event(
    self,
    *,
    connector: str,
    event_id: str,
    event_type: str,
    observed_at: str,
    title: str,
    content: str,
    content_type: str = "text/plain",
    source_uri: str = "",
    source_path: str = "",
    privacy: str = "personal",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return connector_service(self).ingest_connector_event(
        connector=connector, event_id=event_id, event_type=event_type, observed_at=observed_at,
        title=title, content=content, content_type=content_type, source_uri=source_uri,
        source_path=source_path, privacy=privacy, metadata=metadata)


def connector_event_status(
    self,
    connector: str,
    event_id: str,
) -> dict[str, Any]:
    return reader_service(self).status(connector, event_id)


def replay_connector_event(
    self,
    connector: str,
    event_id: str,
) -> dict[str, Any]:
    return connector_service(self).replay_connector_event(connector, event_id)


def _find_connector_quarantine(
    self,
    identity: dict[str, str],
) -> tuple[str, dict[str, Any]] | None:
    return reader_service(self).find_quarantine(identity)


def _replay_result(
    identity: dict[str, str],
    *,
    outcome: str,
    reason: str = "",
    event_path: str = "",
    raw_path: str = "",
    summary_path: str = "",
    commit: dict[str, Any] | None = None,
    embedding_refresh: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return replay_result(identity, outcome=outcome, reason=reason,
        event_path=event_path, raw_path=raw_path, summary_path=summary_path,
        commit=commit, embedding_refresh=embedding_refresh)


def _quarantine_connector_event(
    self,
    event: dict[str, Any],
    reason: str,
) -> dict[str, Any]:
    return connector_service(self).quarantine(event, reason)


def _connector_event_result(
    event: dict[str, Any],
    *,
    outcome: str,
    quarantine_reason: str = "",
    event_path: str = "",
    raw_path: str = "",
    summary_path: str = "",
    commit: dict[str, Any] | None = None,
    embedding_refresh: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return event_result(event, outcome=outcome, quarantine_reason=quarantine_reason,
        event_path=event_path, raw_path=raw_path, summary_path=summary_path,
        commit=commit, embedding_refresh=embedding_refresh)
