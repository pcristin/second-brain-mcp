"""Coordinate local fast-reader admission during standalone capture preparation."""
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
import os
from threading import Lock, get_ident


@dataclass
class _Writers:
    preparing: Counter = field(default_factory=Counter)
    publishing: int = 0


_lock = Lock()
_active = {}


def _reset_in_child():
    global _lock, _active
    _lock = Lock()
    _active = {}


os.register_at_fork(after_in_child=_reset_in_child)


@contextmanager
def capture_preparation(root, enabled):
    """Stop admitting long reader snapshots before trying the exclusive flock."""
    if not enabled:
        yield lambda: None
        return
    owner = get_ident()
    with _lock:
        writers = _active.setdefault(root, _Writers())
        writers.preparing[owner] += 1

    def leave_preparation():
        writers.preparing[owner] -= 1
        if not writers.preparing[owner]:
            del writers.preparing[owner]

    publishing = False

    def begin_publication():
        nonlocal publishing
        with _lock:
            leave_preparation()
            writers.publishing += 1
            publishing = True

    try:
        yield begin_publication
    finally:
        with _lock:
            if publishing:
                writers.publishing -= 1
            else:
                leave_preparation()
            if not writers.preparing and not writers.publishing:
                del _active[root]


def another_capture_preparing(root):
    with _lock:
        writers = _active.get(root)
        return bool(writers and not writers.publishing and writers.preparing
                    and get_ident() not in writers.preparing)
