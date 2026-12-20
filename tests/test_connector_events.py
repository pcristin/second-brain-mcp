"""Pure connector-event envelope contract tests."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path


class ConnectorEventTests(unittest.TestCase):
    def event(self, **overrides):
        event = {
            "connector": "gmail",
            "event_id": "message-1",
            "event_type": "message.received",
            "observed_at": "2026-07-20T18:00:00Z",
            "title": "Useful message",
            "content": "Durable external evidence.",
            "content_type": "text/plain",
            "source_uri": "https://example.invalid/message-1",
            "source_path": "",
            "privacy": "personal",
            "metadata": {"thread_id": "thread-1"},
        }
        event.update(overrides)
        return event

    def accepted_envelope(self):
        from second_brain_mcp.connector_events import (
            accepted_envelope,
            connector_projection_paths,
            normalize_event,
        )

        event = normalize_event(
            self.event(
                content="private body",
                metadata={"note": "private metadata"},
            )
        )
        received_at = "2026-07-20T19:00:00Z"
        raw_path, summary_path = connector_projection_paths(
            event,
            received_at,
        )
        return accepted_envelope(
            event,
            raw_path=raw_path,
            summary_path=summary_path,
            received_at=received_at,
        )

    def test_event_identity_and_payload_hash_are_deterministic(self):
        from second_brain_mcp.connector_events import (
            event_key,
            normalize_event,
            payload_hash,
        )

        first = normalize_event(
            self.event(metadata={"b": "2", "a": "1"})
        )
        second = normalize_event(
            self.event(metadata={"a": "1", "b": "2"})
        )

        expected_key = hashlib.sha256(
            b"gmail\x00message-1"
        ).hexdigest()
        self.assertEqual(event_key("gmail", "message-1"), expected_key)
        self.assertEqual(first["event_key"], expected_key)
        self.assertEqual(first["payload_hash"], second["payload_hash"])
        self.assertEqual(first["payload_hash"], payload_hash(second))
        self.assertEqual(
            first["content_hash"],
            "sha256:" + hashlib.sha256(
                first["content"].encode("utf-8")
            ).hexdigest(),
        )

    def test_paths_are_deterministic_and_do_not_expose_event_id(self):
        from second_brain_mcp.connector_events import (
            accepted_event_rel,
            normalize_event,
            quarantine_event_rel,
        )

        event = normalize_event(
            self.event(event_id="private/upstream/id")
        )

        accepted = accepted_event_rel(event)
        quarantined = quarantine_event_rel(
            event,
            "event_id_payload_conflict",
        )
        self.assertEqual(
            accepted,
            f"raw/events/gmail/{event['event_key']}.json",
        )
        self.assertTrue(
            quarantined.startswith(
                "raw/quarantine/connector-events/gmail/"
                f"{event['event_key']}-"
            )
        )
        self.assertTrue(
            quarantined.endswith(
                event["payload_hash"].removeprefix("sha256:")
                + ".json"
            )
        )
        self.assertNotIn("private", accepted + quarantined)

    def test_normalization_applies_defaults_and_json_scalar_metadata(self):
        from second_brain_mcp.connector_events import normalize_event

        event = normalize_event(
            self.event(
                content_type=None,
                privacy=None,
                source_uri=None,
                source_path=None,
                metadata={
                    "string": "value",
                    "integer": 2,
                    "number": 1.5,
                    "boolean": True,
                    "empty": None,
                },
            )
        )

        self.assertEqual(event["content_type"], "text/plain")
        self.assertEqual(event["privacy"], "personal")
        self.assertEqual(event["source_uri"], "")
        self.assertEqual(event["source_path"], "")
        self.assertEqual(
            list(event["metadata"]),
            ["boolean", "empty", "integer", "number", "string"],
        )
        self.assertEqual(event["quarantine_reason"], "")

    def test_normalization_rejects_invalid_identity_and_nested_metadata(self):
        from second_brain_mcp.connector_events import normalize_event

        invalid = (
            ({"connector": "Gmail"}, "connector"),
            ({"event_id": ""}, "event_id"),
            ({"event_type": "message received"}, "event_type"),
            ({"observed_at": "yesterday"}, "observed_at"),
            ({"metadata": {"nested": {"unsafe": True}}}, "metadata"),
            ({"metadata": {str(index): index for index in range(33)}}, "metadata"),
        )
        for overrides, message in invalid:
            with self.subTest(overrides=overrides):
                with self.assertRaisesRegex(ValueError, message):
                    normalize_event(self.event(**overrides))

    def test_runtime_policy_marks_size_and_content_type_for_quarantine(self):
        from second_brain_mcp.connector_events import normalize_event

        too_large = normalize_event(
            self.event(content="é" * (1024 * 1024 + 1))
        )
        unsupported = normalize_event(
            self.event(content_type="application/octet-stream")
        )

        self.assertEqual(
            too_large["quarantine_reason"],
            "payload_too_large",
        )
        self.assertEqual(
            unsupported["quarantine_reason"],
            "unsupported_content_type",
        )

    def test_envelope_loader_is_strict(self):
        from second_brain_mcp.connector_events import load_envelope

        envelope = self.accepted_envelope()
        with tempfile.TemporaryDirectory() as temp_dir:
            path = (
                Path(temp_dir)
                / "raw"
                / "events"
                / envelope["connector"]
                / f"{envelope['event_key']}.json"
            )
            path.parent.mkdir(parents=True)
            path.write_text(
                json.dumps(envelope),
                encoding="utf-8",
            )
            self.assertEqual(load_envelope(path), envelope)
            wrong_path = path.with_name(f"{'0' * 64}.json")
            wrong_path.write_text(json.dumps(envelope), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "storage path"):
                load_envelope(wrong_path)

            envelope["unknown"] = "unsafe"
            path.write_text(json.dumps(envelope), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "fields"):
                load_envelope(path)

            envelope.pop("unknown")
            envelope["schema_version"] = "99"
            path.write_text(json.dumps(envelope), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "schema"):
                load_envelope(path)

    def test_envelope_loader_rejects_unsafe_paths_and_identity_tampering(self):
        from second_brain_mcp.connector_events import load_envelope

        envelope = self.accepted_envelope()
        with tempfile.TemporaryDirectory() as temp_dir:
            path = (
                Path(temp_dir)
                / "raw"
                / "events"
                / envelope["connector"]
                / f"{envelope['event_key']}.json"
            )
            path.parent.mkdir(parents=True)
            for field, value in (
                ("raw_path", "/tmp/outside.md"),
                ("summary_path", "../outside.md"),
                ("event_key", "0" * 64),
                ("content_hash", "not-a-hash"),
            ):
                with self.subTest(field=field):
                    path.write_text(
                        json.dumps({**envelope, field: value}),
                        encoding="utf-8",
                    )
                    with self.assertRaises(ValueError):
                        load_envelope(path)

    def test_envelope_loader_rejects_semantic_payload_hash_mismatch(self):
        from second_brain_mcp.connector_events import load_envelope

        envelope = self.accepted_envelope()
        with tempfile.TemporaryDirectory() as temp_dir:
            path = (
                Path(temp_dir)
                / "raw"
                / "events"
                / envelope["connector"]
                / f"{envelope['event_key']}.json"
            )
            path.parent.mkdir(parents=True)
            tampered = {**envelope, "event_type": "message.deleted"}
            path.write_text(json.dumps(tampered), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "payload hash"):
                load_envelope(path)

    def test_envelope_loader_rejects_symlinked_storage(self):
        from second_brain_mcp.connector_events import load_envelope

        envelope = self.accepted_envelope()
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            outside = root / "outside.json"
            outside.write_text(json.dumps(envelope), encoding="utf-8")
            path = (
                root
                / "raw"
                / "events"
                / envelope["connector"]
                / f"{envelope['event_key']}.json"
            )
            path.parent.mkdir(parents=True)
            path.symlink_to(outside)

            with self.assertRaisesRegex(ValueError, "symlink"):
                load_envelope(path)

    def test_quarantine_envelope_binds_all_persisted_fields(self):
        from second_brain_mcp.connector_events import (
            load_envelope,
            normalize_event,
            quarantine_envelope,
            quarantine_event_rel,
        )

        event = normalize_event(
            self.event(content_type="application/octet-stream")
        )
        envelope = quarantine_envelope(
            event,
            "unsupported_content_type",
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / quarantine_event_rel(
                event,
                "unsupported_content_type",
            )
            path.parent.mkdir(parents=True)
            tampered = {**envelope, "event_type": "message.deleted"}
            path.write_text(json.dumps(tampered), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "envelope hash"):
                load_envelope(path)

    def test_status_projection_omits_content_and_metadata_values(self):
        from second_brain_mcp.connector_events import status_projection

        status = status_projection(self.accepted_envelope())
        encoded = json.dumps(status)

        self.assertTrue(status["found"])
        self.assertEqual(status["status"], "accepted")
        self.assertNotIn("title", status)
        self.assertNotIn("metadata", status)
        self.assertNotIn("private body", encoded)
        self.assertNotIn("private metadata", encoded)


if __name__ == "__main__":
    unittest.main()
