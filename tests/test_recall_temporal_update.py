from __future__ import annotations

import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from second_brain_mcp.query_cache import QueryEmbeddingCache
from second_brain_mcp.server import Vault


class RecallTemporalUpdateTests(unittest.TestCase):
    def test_cached_candidate_is_reselected_after_canonical_update(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "vault"
            page = root / "wiki" / "decisions" / "legacy-routing.md"
            page.parent.mkdir(parents=True)
            before = (
                b"---\ntitle: Legacy Routing\ntype: decision\nstatus: active\n"
                b"privacy: personal\nscope: atlas\nvalid_from: 2026-01-01\n---\n\n"
                b"# Legacy Routing\n\nLegacy routing used shard amber.\n"
            )
            page.write_bytes(before)
            for command in (
                ["git", "init", "-q", "--initial-branch=main"],
                ["git", "config", "user.name", "Test User"],
                ["git", "config", "user.email", "test@example.invalid"],
                ["git", "add", "wiki/decisions/legacy-routing.md"],
                ["git", "commit", "-q", "-m", "seed"],
            ):
                subprocess.run(command, cwd=root, check=True, capture_output=True)

            vault = Vault(root, write_enabled=True)
            cached_candidate = [{
                "path": "wiki/decisions/legacy-routing.md",
                "title": "Legacy Routing",
                "snippet": "Legacy routing used shard amber.",
                "score": 0.9,
            }]
            with (
                patch.object(QueryEmbeddingCache, "get", return_value=[1.0, 0.0]),
                patch.object(
                    Vault,
                    "_semantic_results_for_embedding",
                    return_value=cached_candidate,
                ),
                patch.object(Vault, "search_wiki", return_value=[]),
            ):
                before_update = vault.recall_context(
                    "routing shard",
                    mode="fast",
                    include_recent=False,
                    include_derived_signals=False,
                    refresh_index=False,
                    scope="atlas",
                    as_of="2026-09-30",
                )
                update = vault.update_memory(
                    operation_id="cached-routing-update-1",
                    previous_paths=["wiki/decisions/legacy-routing.md"],
                    expected_hashes={
                        "wiki/decisions/legacy-routing.md": hashlib.sha256(before).hexdigest()
                    },
                    title="Current Routing",
                    content="Current routing uses shard cobalt.",
                    reason="The canonical route changed.",
                    scope="atlas",
                    effective_at="2026-10-01",
                )
                after_update = vault.recall_context(
                    "routing shard",
                    mode="fast",
                    include_recent=False,
                    include_derived_signals=False,
                    refresh_index=False,
                    scope="atlas",
                    as_of="2026-10-01",
                )

            self.assertEqual(
                before_update["recommended_context"][0]["path"],
                "wiki/decisions/legacy-routing.md",
            )
            self.assertEqual(update["outcome"], "applied")
            self.assertEqual(after_update["cache_status"], "hit")
            self.assertEqual(
                [item["path"] for item in after_update["recommended_context"]],
                [update["path"]],
            )
            self.assertEqual(vault._read_wiki_source_generation(), 1)


if __name__ == "__main__":
    unittest.main()
