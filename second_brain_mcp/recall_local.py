"""Bounded local-work execution for balanced recall."""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import copy_context
from typing import Any, Callable


LOCAL_RECALL_WORKERS = 4
LOCAL_RECALL_EXECUTOR = ThreadPoolExecutor(
    max_workers=LOCAL_RECALL_WORKERS,
    thread_name_prefix="second-brain-local-recall",
)
LOCAL_RECALL_SLOTS = threading.BoundedSemaphore(LOCAL_RECALL_WORKERS)


def submit_timed_local_recall(
    gather_local: Callable[[Any], dict[str, Any]],
    request: Any,
) -> Future[tuple[dict[str, Any], int]] | None:
    if not LOCAL_RECALL_SLOTS.acquire(blocking=False):
        return None

    def gather_with_timing() -> tuple[dict[str, Any], int]:
        started = time.monotonic()
        result = gather_local(request)
        return result, max(0, int((time.monotonic() - started) * 1000))

    try:
        future = LOCAL_RECALL_EXECUTOR.submit(copy_context().run, gather_with_timing)
    except BaseException:
        LOCAL_RECALL_SLOTS.release()
        raise
    future.add_done_callback(lambda _future: LOCAL_RECALL_SLOTS.release())
    return future
