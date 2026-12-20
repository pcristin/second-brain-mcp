"""Private-safe connector status and deterministic quarantine lookup."""
from typing import Any
from .connector_event_context import ConnectorReadContext
from .connector_events import normalize_identity, load_envelope, status_projection, missing_status


class ConnectorEventReader:
    def __init__(self, context: ConnectorReadContext):
        self.context = context

    def status(
        self,
        connector: str,
        event_id: str,
    ) -> dict[str, Any]:
        identity = normalize_identity(connector, event_id)
        accepted_rel = (
            f"raw/events/{identity['connector']}/"
            f"{identity['event_key']}.json"
        )
        accepted_path = self.context.root / accepted_rel
        if accepted_path.exists():
            return status_projection(
                load_envelope(accepted_path),
                event_path=accepted_rel,
            )
        quarantined = self.context.find_quarantine(identity)
        if quarantined:
            rel, envelope = quarantined
            return status_projection(envelope, event_path=rel)
        return missing_status(identity)


    def find_quarantine(
        self,
        identity: dict[str, str],
    ) -> tuple[str, dict[str, Any]] | None:
        folder = (
            self.context.root
            / "raw"
            / "quarantine"
            / "connector-events"
            / identity["connector"]
        )
        matches = list(
            folder.glob(f"{identity['event_key']}-*.json")
        )
        if not matches:
            return None
        candidates = [
            (
                path.relative_to(self.context.root).as_posix(),
                load_envelope(path),
            )
            for path in matches
        ]
        return max(
            candidates,
            key=lambda item: (
                item[1]["received_at"],
                item[0],
            ),
        )
