"""Capture provenance and facade routing into the existing capture coordinator."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from .capture_contexts import CaptureEntryContext
from .capture_service import CapturePorts, capture_memory as coordinate_capture_memory
from .memory_capture import CaptureRequest, SourceReferences


@dataclass(frozen=True)
class CaptureEntryService:
    context: CaptureEntryContext

    def capture_memory(
        self,
        content: str,
        intent: str = "",
        page_type: str | None = None,
        privacy: str = "personal",
        status: str | None = None,
        source_paths: list[str] | None = None,
        source_uris: list[str] | None = None,
        sources: list[str] | None = None,
        speaker: str = "user",
        speaker_role: str = "owner",
        scope: str = "global",
        observed_at: str = "",
        valid_from: str = "",
        valid_until: str = "",
        trust_zone: str = "",
        retention: str = "",
        lineage_parent: str = "",
        purpose: str = "",
    ) -> dict[str, Any]:
        self.context.require_write()

        def route_review(
            *,
            request: CaptureRequest,
            references: SourceReferences,
            source_list: list[str],
            **kwargs: Any,
        ) -> dict[str, Any]:
            provenance = {
                "speaker": request.speaker,
                "speaker_role": request.speaker_role,
                "scope": request.scope,
                "observed_at": request.observed_at,
                "valid_from": request.valid_from,
                "valid_until": request.valid_until,
                "trust_zone": request.trust_zone,
                "retention": request.retention,
                "lineage_parent": request.lineage_parent,
                "source_uri": references.uris[0] if references.uris else "",
                "sources": source_list,
            }
            return self.context.route_review(
                source_list=source_list,
                provenance=provenance,
                **kwargs,
            )

        from .project_writes import current
        binding = current()
        request = CaptureRequest(
            content=content,
            intent=intent,
            page_type=page_type,
            status=status,
            privacy=privacy,
            source_paths=tuple(source_paths or ()),
            source_uris=tuple(source_uris or ()),
            legacy_sources=tuple(sources or ()),
            speaker=speaker,
            speaker_role=speaker_role,
            scope=scope,
            observed_at=observed_at,
            valid_from=valid_from,
            valid_until=valid_until,
            trust_zone=trust_zone,
            retention=retention,
            lineage_parent=lineage_parent,
            purpose=purpose,
            approved_project_id=binding.project_id if binding else "",
        )
        ports = CapturePorts(
            preserve_source=self.context.preserve_source,
            route_review=route_review,
            record_source=self.context.record_source,
        )
        return coordinate_capture_memory(request, ports)
