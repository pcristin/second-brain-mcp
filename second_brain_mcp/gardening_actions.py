"""Recoverable application of exact, evidence-backed garden proposals."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from .gardening_renderers import canonical_json, parse_page, render_review_resolution, review_records
from .memory_gardener import build_proposals
from .memory_operation_validation import (
    MAX_OPERATION_BYTES,
    PreflightConflict,
    validate_canonical_path,
)
from .memory_operations import FileChange, apply_operation
from .gardening_context import GardeningMutationContext


MAX_GARDEN_BATCH = 5
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_PROPOSAL_KEYS = {
    "proposal_id",
    "kind",
    "targets",
    "expected_hashes",
    "evidence",
    "reason",
    "confidence",
    "before",
    "after",
    "preview_mode",
    "preview_anchors",
    "payload_hash",
}
_OPTIONAL_PROPOSAL_KEYS = {"source_date"}


def _reuse_engine_locks(context: GardeningMutationContext):
    """Borrow transaction-engine locks through their nesting-state owner."""
    return context.borrow_transaction()


def apply_gardening(context: GardeningMutationContext, *, proposals: list[dict[str, Any]], operation_id: str) -> dict[str, Any]:
    context.require_write()
    _validate_batch(context, proposals, operation_id)
    submitted_overlap = _overlap_path(proposals)
    if submitted_overlap:
        return {
            "items": [
                _conflict_item(
                    proposal,
                    f"{operation_id}-{index}",
                    "overlapping_targets",
                    path=submitted_overlap,
                )
                for index, proposal in enumerate(proposals, start=1)
            ]
        }
    batch_hash = hashlib.sha256(canonical_json(proposals).encode("utf-8")).hexdigest()
    items: list[dict[str, Any]] = []

    for index, proposal in enumerate(proposals, start=1):
        child_id = f"{operation_id}-{index}"
        metadata = {
            "reason": "apply selected gardening proposal",
            "gardening_batch_sha256": batch_hash,
            "gardening_batch_size": len(proposals),
            "gardening_item_index": index,
            "proposal_id": proposal["proposal_id"],
            "proposal_payload_hash": proposal["payload_hash"],
        }

        semantic_conflict = context.check_proposal(proposal)

        def make_changes(
            selected: dict[str, Any] = proposal,
            *,
            preflight_batch: bool = (index == 1),
        ) -> list[FileChange]:
            regen_inputs = proposals if preflight_batch else [selected]
            regenerated, snapshot = _regenerate_batch(context, regen_inputs)
            known = [candidate for candidate in regenerated if candidate is not None]
            if preflight_batch:
                overlap = _overlap_path(known)
                if overlap:
                    raise PreflightConflict(overlap, "overlapping_targets")
            actual = regenerated[0]
            if actual is None or canonical_json(actual) != canonical_json(selected):
                paths = actual["targets"] if actual is not None else selected["targets"]
                raise PreflightConflict(paths[0] if paths else "", "stale_preview")
            if semantic_conflict:
                raise PreflightConflict(selected['targets'][0],semantic_conflict)
            return _file_changes(actual, snapshot)

        result = apply_operation(
            context.root,
            operation_id=child_id,
            kind="gardening",
            changes=[],
            metadata=metadata,
            change_factory=make_changes,
        )
        conflicts = result.get("conflicts", [])
        item = {
            "proposal_id": proposal["proposal_id"],
            "operation_id": child_id,
            "undo_id": f"{child_id}-undo" if result["outcome"] in {"applied", "already_applied"} else "",
            "outcome": result["outcome"],
            "changed_paths": list(result.get("changed_paths", [])),
            "commit": result.get("commit"),
            "conflicts": conflicts,
        }
        items.append(item)
        stop_reasons = {"overlapping_targets", "operation_id_reused"}
        stop_reason = next(
            (conflict.get("reason") for conflict in conflicts if conflict.get("reason") in stop_reasons),
            "",
        )
        if stop_reason:
            items.extend(
                _conflict_item(proposals[later - 1], f"{operation_id}-{later}", stop_reason)
                for later in range(index + 1, len(proposals) + 1)
            )
            break

    if any(item["outcome"] in {"applied", "already_applied"} for item in items):
        context.after_commit()
    return {"items": items}


def _validate_batch(context: GardeningMutationContext, proposals: Any, operation_id: Any) -> None:
    from .memory_operation_validation import validate_operation_id

    if not isinstance(operation_id, str) or len(operation_id) > 48:
        raise ValueError("operation_id must be at most 48 characters")
    validate_operation_id(operation_id)
    if not isinstance(proposals, list) or not 1 <= len(proposals) <= MAX_GARDEN_BATCH:
        raise ValueError("proposals must contain between one and five items")
    try:
        encoded = canonical_json(proposals).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("proposals must be JSON-compatible") from exc
    if len(encoded) > MAX_OPERATION_BYTES:
        raise ValueError("gardening batch exceeds the 1 MiB request boundary")
    for proposal in proposals:
        if not isinstance(proposal, dict):
            raise ValueError("each proposal must be an object")
        keys = set(proposal)
        if not _PROPOSAL_KEYS <= keys or keys - _PROPOSAL_KEYS - _OPTIONAL_PROPOSAL_KEYS:
            raise ValueError("proposal fields do not match the preview contract")
        if not isinstance(proposal["proposal_id"], str) or not _SHA256.fullmatch(proposal["proposal_id"]):
            raise ValueError("proposal_id must be a SHA-256 digest")
        if not isinstance(proposal["payload_hash"], str) or not _SHA256.fullmatch(proposal["payload_hash"]):
            raise ValueError("payload_hash must be a SHA-256 digest")
        targets = proposal["targets"]
        if (
            not isinstance(targets, list)
            or not targets
            or any(not isinstance(path, str) for path in targets)
            or targets != sorted(set(targets))
        ):
            raise ValueError("proposal targets must be sorted and unique")
        for path in targets:
            validate_canonical_path(context.root, path, operation_kind="gardening")
        if not isinstance(proposal["expected_hashes"], dict) or set(proposal["expected_hashes"]) != set(targets):
            raise ValueError("expected_hashes must exactly match proposal targets")
        if not all(value is None or (isinstance(value, str) and _SHA256.fullmatch(value)) for value in proposal["expected_hashes"].values()):
            raise ValueError("proposal target hashes are invalid")
        if not all(isinstance(proposal[key], dict) for key in ("before", "preview_anchors")):
            raise ValueError("proposal preview fields are invalid")
        if set(proposal["before"]) != set(targets):
            raise ValueError("proposal preview files must exactly match targets")
        if not all(isinstance(value, str) for value in proposal["before"].values()):
            raise ValueError("proposal preview content must be text")
        if isinstance(proposal["after"], dict) and set(proposal["after"]) != set(targets):
            raise ValueError("proposal after files must exactly match targets")
        if isinstance(proposal["after"], dict) and not all(
            isinstance(value, str) for value in proposal["after"].values()
        ):
            raise ValueError("proposal after content must be text")
        if not isinstance(proposal["evidence"], list) or proposal["preview_mode"] not in {"full_files", "review_segments"}:
            raise ValueError("proposal evidence or preview mode is invalid")
        if not isinstance(proposal["reason"], str) or not isinstance(proposal["confidence"], str):
            raise ValueError("proposal description is invalid")
        if "source_date" in proposal and not isinstance(proposal["source_date"], str):
            raise ValueError("proposal source_date is invalid")


def _regenerate_batch(
    context: GardeningMutationContext, requested: list[dict[str, Any]]
) -> tuple[list[dict[str, Any] | None], dict[str, Any]]:
    try:
        with _reuse_engine_locks(context):
            snapshot = context.snapshot("")
            if snapshot["documents_truncated"] or snapshot["reviews_truncated"] or "document_unreadable" in snapshot["warnings"]:
                raise PreflightConflict("", "snapshot_incomplete")
            candidates: dict[str, dict[str, Any]] = {}
            scopes = {""}
            global_candidates = _build_candidates(snapshot, "")
            candidates.update({item["proposal_id"]: item for item in global_candidates})
            for proposal in requested:
                proposal_id = proposal["proposal_id"]
                if proposal_id in candidates:
                    continue
                scope = _proposal_scope(proposal, snapshot)
                if scope and scope not in scopes:
                    scopes.add(scope)
                    scoped = _build_candidates(snapshot, scope)
                    candidates.update({item["proposal_id"]: item for item in scoped})
            return [candidates.get(item["proposal_id"]) for item in requested], snapshot
    except PreflightConflict:
        raise
    except Exception as exc:
        raise PreflightConflict("", "snapshot_unavailable") from exc


def _build_candidates(snapshot: dict[str, Any], scope: str) -> list[dict[str, Any]]:
    proposals, _ = build_proposals(
        scope=scope,
        pages=snapshot["pages"],
        queue_items=snapshot["queue_items"],
        inbox_bytes=snapshot["inbox_bytes"],
        resolved_bytes=snapshot["resolved_bytes"],
        inbox_exists=snapshot["inbox_exists"],
        resolved_exists=snapshot["resolved_exists"],
        all_page_paths=snapshot["all_page_paths"],
    )
    return proposals


def _proposal_scope(proposal: dict[str, Any], snapshot: dict[str, Any]) -> str:
    paths = {
        str(item.get("path", ""))
        for item in proposal["evidence"]
        if isinstance(item, dict) and item.get("role") == "explicit_review_relation"
    }
    scopes = set()
    for page in snapshot["pages"]:
        if page["path"] not in paths:
            continue
        parsed = parse_page(page["text"])
        if parsed is not None:
            scopes.add(str(parsed[0].get("scope") or "").strip())
    return next(iter(scopes)) if len(scopes) == 1 else ""


def _overlap_path(proposals: list[dict[str, Any]]) -> str:
    targets: set[str] = set()
    for proposal in proposals:
        overlap = targets.intersection(proposal["targets"])
        if overlap:
            return sorted(overlap)[0]
        targets.update(proposal["targets"])
    return ""


def _file_changes(proposal: dict[str, Any], snapshot: dict[str, Any]) -> list[FileChange]:
    after = proposal["after"]
    if proposal["kind"] == "resolve_review":
        review_ids = {
            item.get("review_id")
            for item in proposal["evidence"]
            if isinstance(item, dict) and item.get("role") == "review_item"
        }
        if len(review_ids) != 1:
            raise PreflightConflict("reviews/inbox.md", "stale_preview")
        inbox = snapshot["inbox_bytes"].decode("utf-8")
        resolved = snapshot["resolved_bytes"].decode("utf-8")
        records = [
            item for item in review_records(inbox, "reviews/inbox.md", "")
            if item["review_id"] in review_ids and item["status"] == "unresolved"
        ]
        relations = [
            item for item in proposal["evidence"]
            if isinstance(item, dict) and item.get("role") == "explicit_review_relation"
        ]
        if len(records) != 1 or not relations:
            raise PreflightConflict("reviews/inbox.md", "stale_preview")
        rendered = render_review_resolution(
            inbox,
            resolved,
            records[0],
            relations,
            resolved_exists=snapshot["resolved_exists"],
        )
        after = rendered["full_files"]
    return [
        FileChange(
            path,
            proposal["expected_hashes"][path],
            after[path].encode("utf-8"),
        )
        for path in proposal["targets"]
    ]


def _conflict_item(
    proposal: dict[str, Any], operation_id: str, reason: str, *, path: str = ""
) -> dict[str, Any]:
    return {
        "proposal_id": proposal["proposal_id"],
        "operation_id": operation_id,
        "undo_id": "",
        "outcome": "conflict",
        "changed_paths": [],
        "commit": None,
        "conflicts": [{"path": path, "reason": reason}],
    }
