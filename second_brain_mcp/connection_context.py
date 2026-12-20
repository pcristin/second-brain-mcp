"""Explicit filesystem and eligibility ports for read-only connections."""
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class ConnectionContext:
    root: Path
    safe_path: Callable[[str], Path]
    is_active_canonical_page: Callable[[dict[str, Any]], bool]
