"""Explicit consolidation, retraction, retention, and forgetting semantics."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .claim_store import ClaimStore
from .frontmatter import parse_frontmatter, yaml_scalar
from .trust_policy import is_protected_memory


RETENTION_DAYS_RE = re.compile(r"^(\d+)d$")


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _timestamp(value: str = "") -> str:
    return value or datetime.now(timezone.utc).isoformat()


def _replace_frontmatter(text: str, updates: dict[str, str | None]) -> str:
    if not text.startswith("---\n"):
        raise ValueError("memory page must have YAML frontmatter")
    end = text.find("\n---\n", 4)
    if end == -1:
        raise ValueError("memory page has invalid YAML frontmatter")
    lines = text[4:end].splitlines()
    remaining = dict(updates)
    rendered: list[str] = []
    for line in lines:
        key = line.split(":", 1)[0].strip() if ":" in line else ""
        if key in remaining:
            value = remaining.pop(key)
            if value is not None:
                rendered.append(f"{key}: {yaml_scalar(value)}")
        else:
            rendered.append(line)
    for key, value in remaining.items():
        if value is not None:
            rendered.append(f"{key}: {yaml_scalar(value)}")
    return "---\n" + "\n".join(rendered) + text[end:]


class MemoryLifecycle:
    def __init__(self, root: Path, database: Path) -> None:
        self.root = Path(root).resolve()
        self.store = ClaimStore(database)

    def _page(self, path: str) -> tuple[Path, str, dict[str, str]]:
        relative = str(path or "").strip()
        candidate = (self.root / relative).resolve()
        wiki = (self.root / "wiki").resolve()
        if (
            candidate.suffix != ".md"
            or candidate == wiki
            or wiki not in candidate.parents
            or not candidate.exists()
        ):
            raise ValueError("path must identify an existing canonical wiki page")
        text = candidate.read_text(encoding="utf-8")
        metadata = parse_frontmatter(text)
        if metadata is None:
            raise ValueError("memory page must have YAML frontmatter")
        return candidate, text, metadata

    def _event(
        self,
        path: str,
        action: str,
        reason: str,
        created_at: str,
        *,
        target_path: str = "",
        metadata: dict[str, Any] | None = None,
        recorded_path: str = "",
    ) -> None:
        reason_hash = _hash(reason)
        self.store.record_lifecycle_event(
            event_id=_hash(f"{path}|{action}|{created_at}|{target_path}"),
            source_path=recorded_path or path,
            action=action,
            reason_hash=reason_hash,
            created_at=created_at,
            target_path=target_path,
            metadata=metadata,
        )

    def status(self, *, now: str = "") -> dict[str, Any]:
        current = datetime.fromisoformat(_timestamp(now).replace("Z", "+00:00"))
        retention: dict[str, int] = {}
        candidates: list[dict[str, Any]] = []
        wiki = self.root / "wiki"
        for page in sorted(wiki.rglob("*.md")) if wiki.exists() else []:
            text = page.read_text(encoding="utf-8", errors="replace")
            metadata = parse_frontmatter(text) or {}
            policy = metadata.get("retention", "permanent")
            retention[policy] = retention.get(policy, 0) + 1
            match = RETENTION_DAYS_RE.match(policy)
            if not match or metadata.get("retracted_at"):
                continue
            updated = metadata.get("updated") or metadata.get("created")
            try:
                age_days = (current.date() - datetime.fromisoformat(updated).date()).days
            except (TypeError, ValueError):
                continue
            if age_days >= int(match.group(1)):
                candidates.append(
                    {
                        "path": page.relative_to(self.root).as_posix(),
                        "retention": policy,
                        "age_days": age_days,
                    }
                )
        return {
            "retention": retention,
            "expiry_candidates": candidates,
            **self.store.coverage(),
        }

    def retract(
        self,
        path: str,
        *,
        reason: str,
        now: str = "",
    ) -> dict[str, Any]:
        target, text, metadata = self._page(path)
        created_at = _timestamp(now)
        updated = _replace_frontmatter(
            text,
            {
                "status": "archived",
                "pre_retraction_status": metadata.get("status", "active"),
                "retracted_at": created_at,
                "retraction_reason_hash": _hash(reason),
            },
        )
        target.write_text(updated, encoding="utf-8")
        self._event(path, "retracted", reason, created_at)
        return {"path": path, "action": "retracted", "changed_paths": [path]}

    def restore(
        self,
        path: str,
        *,
        reason: str,
        now: str = "",
    ) -> dict[str, Any]:
        target, text, metadata = self._page(path)
        if not metadata.get("retracted_at"):
            raise ValueError("memory is not retracted")
        created_at = _timestamp(now)
        updated = _replace_frontmatter(
            text,
            {
                "status": metadata.get("pre_retraction_status", "active"),
                "pre_retraction_status": None,
                "retracted_at": None,
                "retraction_reason_hash": None,
                "restored_at": created_at,
            },
        )
        target.write_text(updated, encoding="utf-8")
        self._event(path, "restored", reason, created_at)
        return {"path": path, "action": "restored", "changed_paths": [path]}

    def forget(
        self,
        path: str,
        *,
        reason: str,
        confirmation_digest: str = "",
        allow_protected: bool = False,
        now: str = "",
    ) -> dict[str, Any]:
        target, text, metadata = self._page(path)
        content_hash = _hash(text)
        reason_hash = _hash(reason)
        digest = _hash(f"{path}|{content_hash}|{reason_hash}")
        protected = is_protected_memory(path, metadata)
        if not confirmation_digest:
            return {
                "path": path,
                "requires_confirmation": True,
                "confirmation_digest": digest,
                "protected": protected,
            }
        if confirmation_digest != digest:
            raise ValueError("confirmation digest does not match current memory")
        if protected and not allow_protected:
            raise ValueError("protected memory requires allow_protected=true")
        deleted_at = _timestamp(now)
        target.unlink()
        self.store.record_tombstone(
            path_hash=_hash(path),
            content_hash=content_hash,
            reason_hash=reason_hash,
            deleted_at=deleted_at,
            page_type=metadata.get("type", "unknown"),
            protected=protected,
        )
        self._event(
            path,
            "forgotten",
            reason,
            deleted_at,
            metadata={"protected": protected},
            recorded_path=f"sha256:{_hash(path)}",
        )
        return {
            "path": path,
            "action": "forgotten",
            "protected": protected,
            "changed_paths": [path],
        }

    def mark_consolidated(
        self,
        source_paths: list[str],
        target_path: str,
        *,
        now: str = "",
    ) -> dict[str, Any]:
        self._page(target_path)
        created_at = _timestamp(now)
        changed: list[str] = []
        for path in dict.fromkeys(source_paths):
            target, text, _ = self._page(path)
            from .gardening_renderers import render_consolidation_source

            target.write_text(
                render_consolidation_source(
                    text, target_path, consolidated_at=created_at
                ),
                encoding="utf-8",
            )
            self._event(
                path,
                "consolidated",
                "consolidated into semantic memory",
                created_at,
                target_path=target_path,
            )
            changed.append(path)
        return {
            "target_path": target_path,
            "sources_marked": len(changed),
            "changed_paths": changed,
        }
