"""Render and persist review-routed capture through explicit ports."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from .capture_contexts import CaptureRoutingContext
from .memory_capture import review_routing_result


@dataclass(frozen=True)
class CaptureRoutingService:
    context: CaptureRoutingContext

    def route_capture_to_review(
        self,
        *,
        title: str,
        body: str,
        page_type: str,
        status: str,
        privacy: str,
        confidence: str,
        decision_reason: str,
        warnings: list[str],
        routing_reasons: list[str],
        duplicate_candidates: list[dict[str, str]],
        contradiction_candidates: list[dict[str, str]],
        source_list: list[str],
        provenance: dict[str, Any],
    ) -> dict[str, Any]:
        review_content = self.context.capture_review_content(
            body=body,
            page_type=page_type,
            status=status,
            confidence=confidence,
            decision_reason=decision_reason,
            warnings=warnings,
            routing_reasons=routing_reasons,
            duplicate_candidates=duplicate_candidates,
            contradiction_candidates=contradiction_candidates,
            source_list=source_list,
            provenance=provenance,
        )
        review = self.context.append_review(title=title, content=review_content, privacy=privacy)
        return review_routing_result(
            review=review,
            title=title,
            page_type=page_type,
            status=status,
            privacy=privacy,
            confidence=confidence,
            decision_reason=decision_reason,
            warnings=warnings,
            routing_reasons=routing_reasons,
            duplicate_candidates=duplicate_candidates,
            contradiction_candidates=contradiction_candidates,
        )
