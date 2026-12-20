from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

try:
    from .second_brain_test_support import *
except ImportError:
    from second_brain_test_support import *


class RecallTemporalHistoryTests(VaultTestCase):
    def test_public_recall_reports_unbounded_temporal_uncertainty(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        path = "wiki/decisions/legacy.md"
        (root / "wiki" / "decisions").mkdir(parents=True)
        (root / path).write_text(
            "---\ntitle: Legacy\ntype: decision\nstatus: active\n"
            "privacy: personal\n---\n"
            "\n# Legacy\n\nThe service uses the legacy router.",
            encoding="utf-8",
        )
        match = [
            {
                "path": path,
                "title": "Legacy",
                "score": 1.0,
                "snippets": [{"text": "legacy router"}],
            }
        ]

        with patch.object(Vault, "search_wiki", return_value=match):
            result = Vault(root).recall_context(
                "legacy router",
                limit=3,
                include_recent=False,
                include_semantic=False,
                include_derived_signals=False,
                refresh_index=False,
            )

        self.assertIn(f"missing_temporal_bounds:{path}", result["temporal_warnings"])

    def test_historical_recall_fetches_predecessor_when_only_successor_matched(self):
        from second_brain_mcp.server import Vault

        _temp_dir, root = self.make_root()
        (root / "wiki" / "decisions").mkdir(parents=True)
        transition = (datetime.now(timezone.utc) - timedelta(days=2)).date().isoformat()
        old_path = "wiki/decisions/legacy-routing.md"
        new_path = "wiki/decisions/current-routing.md"
        (root / old_path).write_text(
            "---\n"
            "title: Legacy Billing Gateway\n"
            "type: decision\n"
            "status: active\n"
            "privacy: personal\n"
            "scope: atlas\n"
            f"valid_until: {transition}\n"
            f"superseded_by: {new_path}\n"
            "---\n\n"
            "# Legacy Billing Gateway\n\n"
            "Prior billing gateway routed requests through shard amber.",
            encoding="utf-8",
        )
        (root / new_path).write_text(
            "---\n"
            "title: Current Billing Gateway\n"
            "type: decision\n"
            "status: active\n"
            "privacy: personal\n"
            "scope: atlas\n"
            f"valid_from: {transition}\n"
            f"supersedes: [{old_path}]\n"
            "---\n\n"
            "# Current Billing Gateway\n\n"
            "Current billing gateway routes through shard cobalt.",
            encoding="utf-8",
        )
        vault = Vault(root)
        matched_new = [{
            "path": new_path,
            "title": "Current Billing Gateway",
            "score": 1.0,
            "snippets": [{"text": "Current billing gateway routes through shard cobalt."}],
        }]
        with patch.object(Vault, "search_wiki", return_value=matched_new):
            result = vault.recall_context(
                "What was the prior billing gateway?",
                limit=3,
                include_recent=False,
                include_semantic=False,
                include_derived_signals=False,
                refresh_index=False,
                scope="atlas",
            )

        self.assertIn(
            old_path,
            [item["path"] for item in result["recommended_context"]],
        )
        self.assertTrue(
            any(item["path"] == old_path and item["temporal_state"] == "past"
                for item in result["recommended_context"])
        )
