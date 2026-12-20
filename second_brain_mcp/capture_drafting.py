"""Model drafting and concept routing with explicit validation and provider hooks."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from .capture_contexts import CaptureDraftContext
import json
from .memory_capture import normalize_memory_draft, PAGE_TYPES
from .capture_service import PRIVACY_LEVELS


@dataclass(frozen=True)
class CaptureDraftService:
    context: CaptureDraftContext

    def draft_concepts_from_source(
        self,
        content: str = "",
        source_path: str | None = None,
        route: str = "draft_only",
        privacy: str = "personal",
    ) -> dict[str, Any]:
        self.context.require_provider()
        route = self.context.validate_enum(route, {"draft_only", "review", "memory"}, "route")
        privacy = self.context.validate_enum(privacy, PRIVACY_LEVELS, "privacy")
        if route != "draft_only":
            self.context.require_write()
        text = str(content or "").strip()
        if source_path:
            source = self.context.safe_path(source_path)
            text = source.read_text(encoding="utf-8")
        text = self.context.clean_content(text)
        client = self.context.client()
        if hasattr(client, "draft_concepts"):
            drafted = client.draft_concepts(text)
            drafted.setdefault("concepts", [])
            drafted.setdefault("facts", [])
            drafted.setdefault("links", [])
            drafted["mode"] = "openai"
            drafted["review_required"] = True
            drafted["route"] = route
            if route != "draft_only":
                drafted["routed"] = self.context.route_concept_drafts(drafted, route, privacy, source_path)
            return drafted
        facts = self.context.extract_facts(text)
        drafted = {
            "mode": "local_fallback",
            "review_required": True,
            "route": route,
            "concepts": [{"title": fact[:80], "summary": fact} for fact in facts[:5]],
            "facts": facts,
            "links": ["[[Wiki Index]]"],
        }
        if route != "draft_only":
            drafted["routed"] = self.context.route_concept_drafts(drafted, route, privacy, source_path)
        return drafted

    def draft_memory_with_retry(self, content: str, intent: str) -> dict[str, Any]:
        client = self.context.client()
        if not hasattr(client, "draft_memory"):
            raise ValueError("OpenAI client does not support autonomous memory capture")
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                prompt = content
                if attempt:
                    prompt = (
                        "Return valid JSON only with keys title, page_type, status, confidence, "
                        "summary, body, suggested_links, decision_reason, warnings.\n\n"
                        f"Original content:\n{content}"
                    )
                draft = client.draft_memory(prompt, intent=intent)
                if not isinstance(draft, dict):
                    raise ValueError("OpenAI memory draft must be a JSON object")
                missing = [
                    field
                    for field in (
                        "title",
                        "page_type",
                        "status",
                        "confidence",
                        "summary",
                        "body",
                        "suggested_links",
                        "decision_reason",
                        "warnings",
                    )
                    if field not in draft
                ]
                if missing:
                    raise ValueError(f"OpenAI memory draft missing required fields: {', '.join(missing)}")
                scalar_missing = [
                    field
                    for field in ("title", "page_type", "status", "confidence", "summary", "body", "decision_reason")
                    if not str(draft.get(field, "")).strip()
                ]
                if scalar_missing:
                    raise ValueError(f"OpenAI memory draft missing required fields: {', '.join(scalar_missing)}")
                if not isinstance(draft.get("suggested_links"), list) or not isinstance(draft.get("warnings"), list):
                    raise ValueError("OpenAI memory draft list fields must be arrays")
                return draft
            except (json.JSONDecodeError, ValueError, TypeError) as exc:
                last_error = exc
        raise ValueError(f"OpenAI memory draft was malformed after retry: {last_error}") from last_error

    def normalize_memory_draft(
        self,
        draft: dict[str, Any],
        page_type: str | None,
        status: str | None,
    ) -> dict[str, Any]:
        return normalize_memory_draft(
            draft,
            page_type,
            status,
            clean_title=self.context.clean_title,
            clean_content=self.context.clean_content,
            validate_page_type=lambda value: self.context.validate_enum(value, PAGE_TYPES, "page_type"),
            normalize_status=self.context.normalize_status,
            normalize_confidence=self.context.normalize_confidence,
        )

    def route_concept_drafts(
        self,
        drafted: dict[str, Any],
        route: str,
        privacy: str,
        source_path: str | None,
    ) -> list[dict[str, Any]]:
        routed = []
        facts = [str(fact).strip() for fact in drafted.get("facts", []) if str(fact).strip()]
        links = [str(link).strip() for link in drafted.get("links", []) if str(link).strip()]
        sources = [source_path] if source_path else []
        for concept in drafted.get("concepts", [])[:10]:
            title = self.context.clean_title(concept.get("title", "Drafted Concept"))
            summary = str(concept.get("summary", "")).strip() or title
            content_parts = [
                summary,
                "",
                "## Drafted Facts",
                *(f"- {fact}" for fact in facts[:10]),
                "",
                "## Suggested Links",
                *(f"- {link}" for link in links[:10]),
            ]
            content = "\n".join(content_parts).strip()
            if route == "memory":
                result = self.context.save_memory(
                    title=title,
                    content=content,
                    page_type="concept",
                    privacy=privacy,
                    status="draft",
                    confidence="medium",
                    review_required=True,
                    sources=sources,
                )
                routed.append({"title": title, "path": result["path"], "commit": result["commit"]})
            elif route == "review":
                result = self.context.append_review(
                    title=f"Draft concept: {title}",
                    content=content,
                    privacy=privacy,
                )
                routed.append({"title": title, "path": result["path"], "commit": result["commit"]})
            else:
                raise ValueError(f"invalid route: {route}")
        return routed
