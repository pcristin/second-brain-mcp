"""Public update failures identify the action to take without leaking vault data."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from second_brain_mcp.metrics import METRICS_LOG_REL
from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault


class ProtectedUpdateErrors(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tool = ToolExecutor(Vault(self.root, write_enabled=True))
        self.args = {
            "operation_id": "op-private-sentinel",
            "previous_paths": [],
            "expected_hashes": {},
            "title": "Private-sentinel title",
            "content": "Private-sentinel content",
            "reason": "Private-sentinel reason",
            "scope": "garden",
            "effective_at": "2026-12-17",
        }

    def add(self, kind, zone):
        path = f"wiki/{kind}s/private-sentinel-{kind}.md"
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"---\ntitle: Record\ntype: {kind}\ntrust_zone: {zone}\n"
                     "scope: garden\nstatus: active\n---\n- [ ] One open task.\n")
        self.args["previous_paths"].append(path)
        self.args["expected_hashes"][path] = hashlib.sha256(p.read_bytes()).hexdigest()

    def snapshot(self):
        return {p: p.read_bytes() for p in self.root.rglob("*.md")}

    def reject(self, expected):
        before = self.snapshot()
        result = self.tool.execute("update_memory", self.args)
        self.assertTrue(result.is_error)
        self.assertEqual(before, self.snapshot())
        self.assertNotIn("private-sentinel", json.dumps(result.to_wire()).lower())
        msg = result.content[0]["text"]
        self.assertIn(expected, msg)
        metric = json.loads((self.root / METRICS_LOG_REL).read_text().splitlines()[-1])
        self.assertEqual(metric["error_code"], "invalid_arguments")
        self.assertNotIn("private-sentinel", json.dumps(metric).lower())
        return msg

    def test_protected_goal_retries_never_replace_or_duplicate_the_note(self):
        self.add("goal", "protected")
        with patch("second_brain_mcp.memory_operations.apply_operation") as apply:
            for cross_scope in (False, True):
                self.args["allow_cross_scope"] = cross_scope
                message = self.reject("protected_predecessor")
                self.assertIn("Do not retry", message)
                self.assertIn("No pages changed", message)
            apply.assert_not_called()

    def test_person_in_mixed_update_blocks_entire_write(self):
        self.add("decision", "canonical")
        self.add("person", "canonical")
        self.reject("protected_predecessor")

    def test_explicitly_protected_ordinary_type_and_stale_hash(self):
        self.add("concept", "protected")
        self.reject("protected_predecessor")
        self.args["expected_hashes"][self.args["previous_paths"][0]] = "0" * 64
        self.reject("read_page")

    def test_other_validation_cannot_be_confused_with_protection(self):
        self.add("decision", "canonical")
        self.args["scope"] = "elsewhere"
        self.reject("scope")
        self.args["effective_at"] = "2026-02-31"
        self.reject("effective_at")

    def test_arbitrary_value_errors_stay_private(self):
        self.add("decision", "canonical")
        with patch.object(Vault, "update_memory", side_effect=ValueError("protected private-sentinel")):
            result = self.tool.execute("update_memory", self.args)
        self.assertTrue(result.is_error)
        self.assertEqual(result.content[0]["text"], "internal tool error")

    def test_tool_catalog_warns_before_a_write(self):
        info = self.tool.tool_schemas["update_memory"]["description"]
        self.assertIn("protected", info)
        self.assertIn("goal", info)
        self.assertIn("person", info)
        self.assertIn("read_page", info)
