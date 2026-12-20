"""Explicit read-only dependencies of the verification engine."""
from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .triage_config import TriageConfig


@dataclass(frozen=True)
class VerificationContext:
    root: Path
    config: TriageConfig
    client: Any | None
    read_snapshot: Callable[[], AbstractContextManager[int]]

    @classmethod
    def from_source(cls, source) -> VerificationContext:
        """Adapt the legacy Vault only at the compatibility boundary."""
        if isinstance(source, cls):
            return source
        return cls(source.root, source.triage_config, source.typesafe_client,
                   source._wiki_source_read_lock)
