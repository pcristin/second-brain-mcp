"""Coherent review queue snapshots and content-bound pagination."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from .review_context import ReviewReadContext
import re
from . import project_writes, reviews
from .review_pagination import fingerprint_review_queue, paginate_reviews


def _project_blocks(root, raw: bytes, project_id: str) -> bytes:
    """Filter before pagination, including raw output and archives."""
    from .capture_review_promotion import capture_review_project
    selected = []
    for heading, block in reviews.review_blocks(raw.decode("utf-8")):
        try:
            owner = reviews.review_project(block)
            if owner and owner != project_id:
                continue
            if reviews.is_capture_request(reviews.review_heading_title(heading), block):
                owner = capture_review_project(root, block)
            if owner == project_id:
                selected.append(block)
        except ValueError:
            continue
    return "".join(selected).encode("utf-8")


@dataclass(frozen=True)
class ReviewReader:
    context: ReviewReadContext

    def list_reviews(
        self,
        review_id: str = "",
        status: str = "unresolved",
        limit: int = 20,
        include_raw: bool = False,
        cursor: str = "",
    ) -> dict[str, Any]:
        selected_id = str(review_id or "").strip()
        if selected_id and not re.fullmatch(r"[0-9a-f]{16}", selected_id):
            raise ValueError("review_id must be 16 lowercase hexadecimal characters")
        selected_status = self.context.validate_enum(
            str(status or "unresolved"),
            {"all", "resolved", "unresolved"},
            "status",
        )
        safe_limit = max(1, min(int(limit), 100))
        filters = {"review_id": selected_id, "status": selected_status}
        # Match canonical writers' lock order while taking a coherent queue snapshot.
        with self.context.read_snapshot():
            with self.context.mutation():
                binding = project_writes.check_locked(self.context.root)
                inbox_path = self.context.safe_path("reviews/inbox.md", must_exist=False)
                resolved_path = self.context.safe_path("reviews/resolved.md", must_exist=False)
                inbox_bytes = inbox_path.read_bytes() if inbox_path.exists() else b""
                resolved_bytes = resolved_path.read_bytes() if resolved_path.exists() else b""
                from .review_archive import read_archives
                archived_bytes = read_archives(self.context.root)
            if binding:
                filters["project_id"] = binding.project_id
                inbox_bytes, resolved_bytes, archived_bytes = (
                    _project_blocks(self.context.root, raw, binding.project_id)
                    for raw in (inbox_bytes, resolved_bytes, archived_bytes)
                )
        inbox = inbox_bytes.decode("utf-8")
        resolved = resolved_bytes.decode("utf-8")
        items = []
        seen = set()
        for item in [
            *reviews.review_items(inbox, default_status="unresolved"),
            *reviews.review_items(resolved, default_status="resolved"),
            *reviews.review_items(archived_bytes.decode("utf-8"), default_status="resolved"),
        ]:
            if item["review_id"] in seen:
                for index, prior in enumerate(items):
                    if prior["review_id"] == item["review_id"] and prior["status"] == "resolved" and not prior["context"] and item["context"]:
                        items[index] = item
                continue
            seen.add(item["review_id"])
            items.append(item)
        if selected_id:
            items = [item for item in items if item["review_id"] == selected_id]
        elif selected_status != "all":
            items = [item for item in items if item["status"] == selected_status]
        fingerprint = fingerprint_review_queue(inbox_bytes, resolved_bytes + (b"\0" + archived_bytes if archived_bytes else b""), filters)
        page = paginate_reviews(
            items,
            limit=safe_limit,
            cursor=cursor,
            fingerprint=fingerprint,
            filters=filters,
        )
        return {
            "inbox": inbox if include_raw else "",
            "resolved": resolved if include_raw else "",
            **page,
        }
