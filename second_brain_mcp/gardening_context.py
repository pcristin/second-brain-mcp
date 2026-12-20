"""Narrow capabilities needed to apply an already-previewed garden operation."""
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class GardeningMutationContext:
    root: Path
    require_write: Callable[[], None]
    borrow_transaction: Callable[[], AbstractContextManager[None]]
    snapshot: Callable[[str], dict[str, Any]]
    check_proposal: Callable[[dict[str, Any]], str]
    after_commit: Callable[[], None]
