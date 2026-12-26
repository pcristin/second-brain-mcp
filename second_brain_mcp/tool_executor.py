"""Transport-neutral execution for Second Brain MCP tools."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any

from .metrics import record_metric
from .client_project import SCOPED_READS, WIKI_TOOLS, apply_default
from .project_writes import authorize
from .security_audit import REQUEST_CONTEXT, append_security_event
from .recall_diagnostics import capture_recall_diagnostics, current_recall_diagnostic_trace
from .release_identity import current_release_id
from .schema_validation import SchemaValidationError, validate_schema
from .tool_catalog import tool_definitions
from .tool_contracts import normalize_tool_result
from .tool_registry import build_tool_registry
from .tasks import PUBLIC_ERRORS as TASK_ERRORS


INTERNAL_TOOL_ERROR = "internal tool error"

# Only fixed validation messages may cross the boundary. Arbitrary ValueError
# text can contain caller content or internal details and must remain private.
PUBLIC_WRITE_VALIDATION_ERRORS = {
    name: frozenset({
        "title is required",
        "title is too long",
        "title appears to contain sensitive material",
        "content is required",
        f"content is too long (maximum {limit} characters)",
        "content appears to contain sensitive material",
        "notes appear to contain sensitive material",
    })
    for name, limit in (("save_memory", 20000), ("ingest_source", 1000000))
}
PUBLIC_WRITE_VALIDATION_ERRORS['apply_triage']=frozenset({
    'stale_source','stale_candidate','stale_catalog','stale_policy','stale_review',
    'review_binding','inactive_proposal','unknown_proposal','ineligible',
    'triage_disabled','uncommitted_evidence','blocked_evidence',
    'review_requires_promotion','triage_operation_conflict','contradictory_proposals',
})
PUBLIC_WRITE_VALIDATION_ERRORS['register_project']=frozenset({
    'stale_reference','unknown_project_id','ambiguous_project_id',
    'missing_project_expected_hash','project_registration_conflict',
})
PUBLIC_WRITE_VALIDATION_ERRORS["update_memory"] = PUBLIC_WRITE_VALIDATION_ERRORS["save_memory"] | frozenset({
    "effective_at must be an ISO date or datetime",
    "effective_at precedes a predecessor's valid_from",
    "effective_at must precede predecessor valid_until",
    "expected_hashes must exactly match previous_paths",
    "predecessor scope does not match destination scope",
    "predecessor metadata differs; update separately without merging attribution",
    "replacement would create a supersession cycle",
    "replacement path already exists",
})
PUBLIC_WRITE_VALIDATION_ERRORS["manage_task"] = TASK_ERRORS
PUBLIC_WRITE_VALIDATION_ERRORS["list_commitments"] = frozenset({
    "today must be a valid calendar date in YYYY-MM-DD format",
    "scope must be an exact string without surrounding whitespace",
})

from .taxonomy_filters import FILTER_TOOLS
for _filter_tool in FILTER_TOOLS:
    PUBLIC_WRITE_VALIDATION_ERRORS[_filter_tool] = frozenset({
        "tag_match must be 'and' or 'or'",
        'category must be a known nonblank catalog category',
        'tags must be a list containing at most 16 catalog tags',
        'tags must contain known nonblank catalog tags',
    })
for _tool in WIKI_TOOLS | SCOPED_READS:
    PUBLIC_WRITE_VALIDATION_ERRORS[_tool] = PUBLIC_WRITE_VALIDATION_ERRORS.get(_tool, frozenset()) | {
        "project must identify one registered project"
    }
PUBLIC_WRITE_VALIDATION_ERRORS['get_memory_catalog'] = frozenset({
    'category must be a known nonblank catalog category',
    'query must be a string of at most 2000 characters',
    'limit must be an integer between 1 and 100',
    'offset must be a nonnegative integer',
})


@dataclass(frozen=True)
class ToolExecutionResult:
    """A transport-independent MCP tool result."""

    content: list[dict[str, str]]
    structured_content: dict[str, Any] | None
    is_error: bool

    def to_wire(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "content": self.content,
            "isError": self.is_error,
        }
        if self.structured_content is not None:
            payload["structuredContent"] = self.structured_content
        return payload


class UnknownToolError(Exception):
    """A sanitized error for unknown tool names."""


class _PublicToolError(Exception):
    """An executor-created error that is safe to expose to callers."""


def _public_schema_detail(
    error: SchemaValidationError,
    schema: dict[str, Any],
) -> str:
    """Retain declared field context without echoing caller-chosen keys."""
    path, separator, detail = str(error).partition(": ")
    if not separator:
        return "schema mismatch"
    if path.startswith("$."):
        field = path[2:].split(".", 1)[0].split("[", 1)[0]
        properties = schema.get("properties", {})
        if isinstance(properties, dict) and field in properties:
            return f"{field}: {detail}"
    return detail


class ToolExecutor:
    """Validate, run, audit, and measure a declared vault tool."""

    def __init__(self, vault: Any) -> None:
        self.vault = vault
        self.release_id = current_release_id(vault.root)
        from .tool_spec import build_tool_specs, selected_profile
        self.profile = selected_profile()
        specs = build_tool_specs(vault)
        self.all_tool_registry = {spec.name: spec.handler for spec in specs}
        selected = [spec for spec in specs if spec.available(vault, self.profile)]
        self.tool_registry = {spec.name: spec.handler for spec in selected}
        self.tool_schemas = {spec.name: spec.definition for spec in selected}

    def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        default_project: str | None = None,
    ) -> ToolExecutionResult:
        context = {**(REQUEST_CONTEXT.get() or {"transport": "unknown"}),
                   "tool_call_id": uuid.uuid4().hex}
        token = REQUEST_CONTEXT.set(context)
        try:
            with capture_recall_diagnostics():
                return self._execute(name, arguments, default_project)
        finally:
            REQUEST_CONTEXT.reset(token)

    def _execute(self, name: str, arguments: dict[str, Any], default_project=None) -> ToolExecutionResult:
        started = time.monotonic()
        name = str(name or "")
        arguments = arguments or {}
        handler = self.tool_registry.get(name)
        if handler is None:
            unavailable = self.all_tool_registry.get(name)
            if unavailable is not None:
                missing = []
                if unavailable.requires_write and not self.vault.write_enabled:
                    missing.append("--enable-write")
                if (
                    unavailable.requires_openai
                    and not self.vault.openai_enabled
                ):
                    missing.append("--enable-openai")
                error = (
                    f"tool unavailable: {name} requires "
                    f"{', '.join(missing) or 'a tool profile that includes it'}"
                )
                duration_ms = int((time.monotonic() - started) * 1000)
                self._audit_best_effort(
                    name,
                    arguments,
                    ok=False,
                    error=error,
                    duration_ms=duration_ms,
                )
                self._metric_best_effort(
                    name, ok=False, duration_ms=duration_ms,
                    diagnostics={"error_code": "tool_unavailable", "failure_stage": "dispatch"},
                )
                return ToolExecutionResult(
                    [{"type": "text", "text": error}], None, True
                )
            duration_ms = int((time.monotonic() - started) * 1000)
            self._audit_best_effort(
                "unknown_tool",
                {
                    "unknown_tool": {
                        "tool_name_sha256": hashlib.sha256(
                            name.encode("utf-8")
                        ).hexdigest(),
                    },
                    "arguments": arguments,
                },
                ok=False,
                error="unknown tool",
                duration_ms=duration_ms,
            )
            self._metric_best_effort(
                "unknown_tool", ok=False, duration_ms=duration_ms,
                diagnostics={"error_code": "unknown_tool", "failure_stage": "dispatch"},
            )
            raise UnknownToolError("invalid params")
        failure_stage = "input_validation"
        try:
            try:
                input_schema = self.tool_schemas[name]["inputSchema"]
                validate_schema(arguments, input_schema)
            except SchemaValidationError as exc:
                safe_detail = _public_schema_detail(exc, input_schema)
                raise _PublicToolError(
                    f"invalid tool arguments: {safe_detail}"
                ) from exc
            failure_stage = "handler"
            if default_project:
                arguments = apply_default(self.vault, name, arguments, default_project)
            with authorize(self.vault, handler, arguments, default_project) as arguments:
                result = normalize_tool_result(name, handler.invoke(arguments))
            failure_stage = "output_validation"
            try:
                validate_schema(result, self.tool_schemas[name]["outputSchema"])
            except SchemaValidationError as exc:
                raise _PublicToolError(
                    f"{name} returned invalid structured output"
                ) from exc
        except Exception as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            public_error = (
                str(exc)
                if isinstance(exc, _PublicToolError)
                else INTERNAL_TOOL_ERROR
            )
            if type(exc) is ValueError:
                allowed = PUBLIC_WRITE_VALIDATION_ERRORS.get(name, frozenset())
                if str(exc) in allowed:
                    public_error = f"invalid tool arguments: {str(exc)}"
            from .public_errors import safe_error
            public_error = safe_error(name, exc) or public_error
            self._audit_best_effort(
                name,
                arguments,
                ok=False,
                error=public_error,
                duration_ms=duration_ms,
            )
            structured_error: dict[str, Any] = {"error": public_error}
            if name == "capture_memory":
                structured_error.update(
                    {
                        "outcome": "system_failure",
                        "degraded": False,
                        "degraded_reasons": [],
                    }
                )
                from .capture_failures import failure_details
                structured_error.update(failure_details(exc))
            from .tool_failure_diagnostics import failure_diagnostics
            self._metric_best_effort(
                name,
                diagnostics=failure_diagnostics(exc, failure_stage, public_error),
                ok=False,
                duration_ms=duration_ms,
                result={"tool": name, **structured_error},
            )
            try:
                validate_schema(
                    structured_error,
                    self.tool_schemas[name]["outputSchema"],
                )
            except SchemaValidationError:
                structured_error = None
            return ToolExecutionResult(
                [{"type": "text", "text": public_error}],
                structured_error,
                True,
            )
        duration_ms = int((time.monotonic() - started) * 1000)
        self._audit_best_effort(
            name,
            arguments,
            ok=True,
            result=result,
            duration_ms=duration_ms,
        )
        self._metric_best_effort(
            name, ok=True, duration_ms=duration_ms, result=result
        )
        return ToolExecutionResult(
            [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
            result,
            False,
        )

    def _audit_best_effort(
        self,
        name: str,
        arguments: dict[str, Any],
        **fields: Any,
    ) -> None:
        try:
            self.vault.audit_tool_call(name, arguments, **fields)
        except Exception:
            return

    def _metric_best_effort(
        self,
        name: str,
        *,
        ok: bool,
        duration_ms: int,
        result: Any = None,
        diagnostics: dict[str, Any] | None = None,
    ) -> None:
        context = REQUEST_CONTEXT.get() or {}
        trace = current_recall_diagnostic_trace()
        local = {}
        changes = []
        write_steps = {}
        capture_overlap_snapshot = False
        for event in trace.snapshot() if trace is not None else []:
            if event.get("event") == "local_step" and "step" in event:
                step = event["step"]
                local[step] = local.get(step, 0) + event.get("duration_ms", 0)
            elif event.get("event") == "write_step" and "step" in event:
                step = event["step"]
                write_steps[step] = write_steps.get(step, 0) + event.get("duration_ms", 0)
            elif event.get("event") == "capture_overlap_snapshot":
                capture_overlap_snapshot = True
            elif event.get("event") == "generation_changed":
                changes.append(event.get("phase"))
        append_security_event(self.vault.root, "tool_call", **context,
                              tool=name, ok=ok, duration_ms=duration_ms,
                              release_id=self.release_id, local_steps_ms=local, generation_changes=changes,
                              write_steps_ms=write_steps, capture_overlap_snapshot=capture_overlap_snapshot,
                              **(diagnostics or {}))
        try:
            self._record_tool_metric(
                name,
                ok=ok,
                duration_ms=duration_ms,
                result=result,
                diagnostics=diagnostics,
            )
        except Exception:
            return

    def _record_tool_metric(
        self,
        name: str,
        *,
        ok: bool,
        duration_ms: int,
        result: Any = None,
        diagnostics: dict[str, Any] | None = None,
    ) -> None:
        if name == "metrics_status":
            return
        result_fields = result if isinstance(result, dict) else {}
        degraded_reasons = result_fields.get("degraded_reasons", [])
        if not isinstance(degraded_reasons, list):
            degraded_reasons = []
        stage_timings = result_fields.get("stage_timings_ms", {})
        if not isinstance(stage_timings, dict):
            stage_timings = {}
        metric_fields = {
            f"stage_{stage}_ms": int(value)
            for stage, value in stage_timings.items()
            if isinstance(stage, str)
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        }
        from .jev_metrics import record_judgment
        record_judgment(self.vault.root, name, result_fields)
        if name == "recall_context":
            selection = result_fields.get("retrieval_selection")
            route = selection.get("rerank_route") if isinstance(selection, dict) else None
            if route in ("local", "local_then_provider", "provider"):
                metric_fields["rerank_route"] = route
            failure = result_fields.get("rerank_failure_code")
            if failure in ("deadline_exhausted","provider_busy","api_error","local_unavailable"):
                metric_fields["rerank_failure_code"] = failure
        record_metric(
            self.vault.root,
            "tool_call",
            release_id=self.release_id,
            request_id=(REQUEST_CONTEXT.get() or {}).get("request_id", ""),
            tool_call_id=(REQUEST_CONTEXT.get() or {}).get("tool_call_id", ""),
            **(diagnostics or {}),
            tool=name,
            ok=ok,
            duration_ms=duration_ms,
            outcome=str(result_fields.get("outcome") or ""),
            connector=str(result_fields.get("connector") or ""),
            quarantine_reason=str(
                result_fields.get("quarantine_reason") or ""
            ),
            mode=str(result_fields.get("mode_used") or ""),
            degraded=bool(result_fields.get("degraded")),
            degraded_reasons="|".join(
                str(reason)
                for reason in degraded_reasons
                if isinstance(reason, (str, int, float, bool))
            ),
            cache_status=str(result_fields.get("cache_status") or ""),
            rerank_status=str(result_fields.get("rerank_status") or ""),
            **metric_fields,
        )
