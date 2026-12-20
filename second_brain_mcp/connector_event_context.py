"""Named ports for connector readers and mutation workflows."""
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, ContextManager
from .source_projection import SourceProjectionContext
from .connector_projection_integrity import ConnectorProjectionContext


@dataclass(frozen=True)
class ConnectorReadContext:
    root: Path
    find_quarantine: Callable[[dict[str, str]], tuple[str, dict[str, Any]] | None]


@dataclass(frozen=True)
class ConnectorEventContext(ConnectorReadContext):
    require_write: Callable[[], None]
    canonical_mutation: Callable[[], ContextManager]
    clean_title: Callable[[str], str]
    projection: SourceProjectionContext
    integrity: ConnectorProjectionContext
    append_log: Callable[[str, str, list[str]], str]
    commit: Callable[[list[str], str], dict[str, Any]]
    refresh_embeddings: Callable[[], dict[str, Any]]
    event_result: Callable[..., dict[str, Any]]
    replay_result: Callable[..., dict[str, Any]]
    quarantine: Callable[[dict[str, Any], str], dict[str, Any]]
