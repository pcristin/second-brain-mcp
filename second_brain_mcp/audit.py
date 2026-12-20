"""Audit log helpers for MCP tool calls."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


AUDIT_LOG_REL = ".second-brain-cache/audit.jsonl"


def audit_paths(value: Any) -> list[str]:
    paths: set[str] = set()

    def visit(item: Any) -> None:
        if isinstance(item, dict):
            for key, nested in item.items():
                if key in {"path", "raw_path", "summary_path"} and isinstance(nested, str):
                    paths.add(nested)
                else:
                    visit(nested)
        elif isinstance(item, list):
            for nested in item:
                visit(nested)

    visit(value)
    return sorted(paths)


def write_audit_record(
    root: Path,
    tool: str,
    arguments: dict[str, Any],
    ok: bool,
    duration_ms: int,
    result: Any | None = None,
    error: str | None = None,
) -> None:
    audit_path = root / AUDIT_LOG_REL
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    paths = audit_paths(result)
    if tool == "forget_memory":
        paths = [
            "sha256:" + hashlib.sha256(path.encode("utf-8")).hexdigest()
            for path in paths
        ]
    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "tool": tool,
        "ok": ok,
        "duration_ms": duration_ms,
        "arguments_sha256": hashlib.sha256(
            json.dumps(arguments, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest(),
        "paths": paths,
    }
    from .security_audit import REQUEST_CONTEXT
    context = REQUEST_CONTEXT.get() or {}
    for key in ("request_id", "tool_call_id"):
        if key in context:
            record[key] = context[key]
    if error:
        record["error"] = (
            "forget_memory failed" if tool == "forget_memory" else error[:500]
        )
    with audit_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n")
