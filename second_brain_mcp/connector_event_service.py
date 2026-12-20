"""Explicit connector ingestion, quarantine and replay workflows."""

from __future__ import annotations

from .connector_event_context import ConnectorEventContext

from typing import Any

from .connector_projection_integrity import (
    connector_provenance,
    retained_source_content,
    summary_matches,
)
from .connector_events import (
    accepted_envelope,
    accepted_event_rel,
    atomic_write_json,
    connector_projection_paths,
    load_envelope,
    normalize_event,
    normalize_identity,
    quarantine_envelope,
    quarantine_event_rel,
    utc_now,
)
from .memory_capture import SENSITIVE_RE
from .memory_validation import classify_sources
from .file_rollback import rollback_files, snapshot_files
from .source_projection import (
    write_source_projection,
    write_source_summary_projection,
)


class ConnectorEventService:
    def __init__(self, context: ConnectorEventContext):
        self.context = context

    def ingest_connector_event(
        self,
        *,
        connector: str,
        event_id: str,
        event_type: str,
        observed_at: str,
        title: str,
        content: str,
        content_type: str = "text/plain",
        source_uri: str = "",
        source_path: str = "",
        privacy: str = "personal",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.context.require_write()
        event = normalize_event(
            {
                "connector": connector,
                "event_id": event_id,
                "event_type": event_type,
                "observed_at": observed_at,
                "title": title,
                "content": content,
                "content_type": content_type,
                "source_uri": source_uri,
                "source_path": source_path,
                "privacy": privacy,
                "metadata": metadata or {},
            }
        )
        with self.context.canonical_mutation():
            accepted_rel = accepted_event_rel(event)
            accepted_path = self.context.root / accepted_rel
            if accepted_path.exists():
                existing = load_envelope(accepted_path)
                if existing["payload_hash"] == event["payload_hash"]:
                    return self.context.event_result(
                        event,
                        outcome="duplicate",
                        event_path=accepted_rel,
                        raw_path=existing["raw_path"],
                        summary_path=existing["summary_path"],
                    )
                return self.context.quarantine(
                    event,
                    "event_id_payload_conflict",
                )
            reason = event["quarantine_reason"]
            if not reason and (
                SENSITIVE_RE.search(event["title"])
                or SENSITIVE_RE.search(event["content"])
            ):
                reason = "sensitive_content"
            if not reason:
                try:
                    references = classify_sources(
                        source_paths=[event["source_path"]]
                        if event["source_path"]
                        else [],
                        source_uris=[event["source_uri"]]
                        if event["source_uri"]
                        else [],
                    )
                except ValueError:
                    reason = "unsafe_source_provenance"
            if reason:
                return self.context.quarantine(event, reason)
            safe_title = self.context.clean_title(event["title"])
            safe_content = event["content"].strip()
            received_at = utc_now()
            raw_rel, summary_rel = connector_projection_paths(
                event,
                received_at,
            )
            slug = f"{event['connector']}-{event['event_key']}"
            rollback = snapshot_files(
                self.context.root,
                [
                    accepted_rel,
                    raw_rel,
                    summary_rel,
                    "wiki/sources/index.md",
                    "wiki/log.md",
                ],
            )
            try:
                projection = write_source_projection(
                    self.context.projection,
                    title=safe_title,
                    content=safe_content,
                    source_path=(
                        references.paths[0] if references.paths else ""
                    ),
                    source_uri=(
                        references.uris[0] if references.uris else ""
                    ),
                    privacy=event["privacy"],
                    source_type=event["content_type"],
                    notes="",
                    provenance={
                        "connector": event["connector"],
                        "connector_event_id": event["event_id"],
                        "connector_event_type": event["event_type"],
                        "connector_event_key": event["event_key"],
                        "observed_at": event["observed_at"],
                        "content_type": event["content_type"],
                    },
                    preferred_slug=slug,
                    projection_date=received_at[:10],
                )
                envelope = accepted_envelope(
                    event,
                    raw_path=projection["raw_path"],
                    summary_path=projection["summary_path"],
                    received_at=received_at,
                )
                atomic_write_json(accepted_path, envelope)
                log_rel = self.context.append_log(
                    "connector_event",
                    event["event_key"],
                    [
                        accepted_rel,
                        projection["raw_path"],
                        projection["summary_path"],
                    ],
                )
                commit = self.context.commit(
                    [
                        accepted_rel,
                        *projection["changed_paths"],
                        log_rel,
                    ],
                    (
                        f"connector: ingest {event['connector']} "
                        f"{event['event_key'][:12]}"
                    ),
                )
                if not commit.get("committed"):
                    raise RuntimeError("connector event commit failed")
            except Exception:
                rollback_files(self.context.root, rollback)
                raise
            refresh = (
                self.context.refresh_embeddings()
            )
            return self.context.event_result(
                event,
                outcome="accepted",
                event_path=accepted_rel,
                raw_path=projection["raw_path"],
                summary_path=projection["summary_path"],
                commit=commit,
                embedding_refresh=refresh,
            )


    def replay_connector_event(
        self,
        connector: str,
        event_id: str,
    ) -> dict[str, Any]:
        self.context.require_write()
        identity = normalize_identity(connector, event_id)
        accepted_rel = (
            f"raw/events/{identity['connector']}/"
            f"{identity['event_key']}.json"
        )
        accepted_path = self.context.root / accepted_rel
        if not accepted_path.exists():
            quarantined = self.context.find_quarantine(identity)
            return self.context.replay_result(
                identity,
                outcome="not_replayable",
                reason="quarantined" if quarantined else "not_found",
                event_path=quarantined[0] if quarantined else "",
            )
        with self.context.canonical_mutation():
            envelope = load_envelope(accepted_path)
            content = retained_source_content(
                self.context.integrity,
                envelope,
            )
            if content is None:
                return self.context.replay_result(
                    identity,
                    outcome="not_replayable",
                    reason="source_body_unavailable",
                    event_path=accepted_rel,
                    raw_path=envelope["raw_path"],
                    summary_path=envelope["summary_path"],
                )
            if summary_matches(self.context.integrity, envelope, content):
                return self.context.replay_result(
                    identity,
                    outcome="already_applied",
                    event_path=accepted_rel,
                    raw_path=envelope["raw_path"],
                    summary_path=envelope["summary_path"],
                )
            rollback = snapshot_files(
                self.context.root,
                [
                    envelope["summary_path"],
                    "wiki/sources/index.md",
                    "wiki/log.md",
                ],
            )
            try:
                summary = write_source_summary_projection(
                    self.context.projection,
                    title=envelope["title"],
                    content=content,
                    raw_rel=envelope["raw_path"],
                    summary_rel=envelope["summary_path"],
                    source_uri=envelope["source_uri"],
                    privacy=envelope["privacy"],
                    source_type=envelope["content_type"],
                    content_hash=envelope["content_hash"],
                    notes="",
                    provenance=connector_provenance(envelope),
                    today=envelope["received_at"][:10],
                )
                log_rel = self.context.append_log(
                    "connector_event_replay",
                    identity["event_key"],
                    summary["changed_paths"],
                )
                commit = self.context.commit(
                    [*summary["changed_paths"], log_rel],
                    (
                        f"connector: replay {identity['connector']} "
                        f"{identity['event_key'][:12]}"
                    ),
                )
                if not commit.get("committed"):
                    raise RuntimeError(
                        "connector event replay commit failed"
                    )
            except Exception:
                rollback_files(self.context.root, rollback)
                raise
            return self.context.replay_result(
                identity,
                outcome="replayed",
                event_path=accepted_rel,
                raw_path=envelope["raw_path"],
                summary_path=envelope["summary_path"],
                commit=commit,
                embedding_refresh=self.context.refresh_embeddings(),
            )


    def quarantine(
        self,
        event: dict[str, Any],
        reason: str,
    ) -> dict[str, Any]:
        rel = quarantine_event_rel(event, reason)
        path = self.context.root / rel
        if path.exists():
            existing = load_envelope(path)
            if (
                existing["payload_hash"] != event["payload_hash"]
                or existing["quarantine_reason"] != reason
            ):
                raise ValueError("connector quarantine path collision")
            return self.context.event_result(
                event,
                outcome="quarantined",
                quarantine_reason=existing["quarantine_reason"],
                event_path=rel,
            )
        rollback = snapshot_files(
            self.context.root,
            [rel, "wiki/log.md"],
        )
        try:
            atomic_write_json(
                path,
                quarantine_envelope(event, reason),
            )
            log_rel = self.context.append_log(
                "connector_event_quarantine",
                event["event_key"],
                [rel],
            )
            commit = self.context.commit(
                [rel, log_rel],
                (
                    f"connector: quarantine {event['connector']} "
                    f"{event['event_key'][:12]}"
                ),
            )
            if not commit.get("committed"):
                raise RuntimeError(
                    "connector event quarantine commit failed"
                )
        except Exception:
            rollback_files(self.context.root, rollback)
            raise
        return self.context.event_result(
            event,
            outcome="quarantined",
            quarantine_reason=reason,
            event_path=rel,
            commit=commit,
        )
