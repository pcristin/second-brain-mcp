"""Bounded shared execution for provider-backed recall operations."""

from __future__ import annotations

import math
import threading
import time
from contextvars import copy_context
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FutureTimeout
from typing import Callable, TypeVar

from .recall_diagnostics import (
    current_recall_diagnostic_trace,
    record_recall_diagnostic,
)


T = TypeVar("T")


class ProviderBusyError(RuntimeError):
    """The bounded provider capacity was not available before admission expired."""


class ProviderDeadlineError(TimeoutError):
    """The request no longer had enough budget for a provider operation."""


class ProviderCallScheduler:
    """Admit at most ``max_in_flight`` calls and retain slots until work exits."""

    def __init__(
        self,
        *,
        max_in_flight: int = 4,
        admission_timeout_seconds: float = 0.05,
        minimum_budget_seconds: float = 0.1,
    ) -> None:
        if max_in_flight < 1:
            raise ValueError("max_in_flight must be positive")
        if admission_timeout_seconds < 0:
            raise ValueError("admission_timeout_seconds cannot be negative")
        if minimum_budget_seconds <= 0:
            raise ValueError("minimum_budget_seconds must be positive")
        self.max_in_flight = int(max_in_flight)
        self.admission_timeout_seconds = float(admission_timeout_seconds)
        self.minimum_budget_seconds = float(minimum_budget_seconds)
        self._slots = threading.BoundedSemaphore(self.max_in_flight)
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_in_flight,
            thread_name_prefix="second-brain-provider",
        )

    def call(
        self,
        operation: Callable[[float], T],
        *,
        timeout_seconds: float,
        admission_timeout_seconds: float | None = None,
        diagnostic_kind: str = "provider",
    ) -> T:
        trace = current_recall_diagnostic_trace()
        admission_started = time.monotonic()
        admission_wait_ms = 0
        operation_started: float | None = None
        slot_acquired = False
        outcome = "error"
        try:
            budget = float(timeout_seconds)
            if not math.isfinite(budget) or budget < self.minimum_budget_seconds:
                raise ProviderDeadlineError("provider budget exhausted")
            deadline = time.monotonic() + budget
            admission_cap = (
                self.admission_timeout_seconds
                if admission_timeout_seconds is None
                else max(0.0, float(admission_timeout_seconds))
            )
            admission_budget = min(
                admission_cap,
                max(0.0, budget - self.minimum_budget_seconds),
            )
            if not self._slots.acquire(timeout=admission_budget):
                admission_wait_ms = max(
                    0,
                    int((time.monotonic() - admission_started) * 1000),
                )
                outcome = "provider_busy"
                raise ProviderBusyError("provider_busy")
            slot_acquired = True
            admission_wait_ms = max(
                0,
                int((time.monotonic() - admission_started) * 1000),
            )
            remaining = deadline - time.monotonic()
            if remaining < self.minimum_budget_seconds:
                raise ProviderDeadlineError("provider budget exhausted before admission")
            future = self._executor.submit(
                copy_context().run,
                self._invoke_with_remaining_budget,
                operation,
                deadline,
            )
            future.add_done_callback(self._release_slot)
            slot_acquired = False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                future.cancel()
                raise ProviderDeadlineError("provider deadline exhausted")
            operation_started = time.monotonic()
            try:
                result = future.result(timeout=remaining)
            except FutureTimeout as exc:
                future.cancel()
                raise ProviderDeadlineError(
                    "provider operation exceeded its request deadline"
                ) from exc
            outcome = "success"
            return result
        except ProviderBusyError:
            outcome = "provider_busy"
            raise
        except ProviderDeadlineError:
            outcome = "deadline_exhausted"
            raise
        except Exception:
            outcome = "error"
            raise
        finally:
            if slot_acquired:
                self._slots.release()
            operation_wait_ms = (
                max(0, int((time.monotonic() - operation_started) * 1000))
                if operation_started is not None
                else 0
            )
            if trace is not None:
                record_recall_diagnostic(
                    "provider_call",
                    trace=trace,
                    kind=diagnostic_kind,
                    admission_wait_ms=admission_wait_ms,
                    operation_wait_ms=operation_wait_ms,
                    outcome=outcome,
                )

    def _invoke_with_remaining_budget(
        self,
        operation: Callable[[float], T],
        deadline: float,
    ) -> T:
        remaining = deadline - time.monotonic()
        if remaining < self.minimum_budget_seconds:
            raise ProviderDeadlineError("provider budget exhausted before network call")
        return operation(remaining)

    def _release_slot(self, _future: Future[object]) -> None:
        self._slots.release()

    def shutdown(self, *, wait: bool = True) -> None:
        self._executor.shutdown(wait=wait, cancel_futures=True)


PROVIDER_CALL_SCHEDULER = ProviderCallScheduler(max_in_flight=4)
