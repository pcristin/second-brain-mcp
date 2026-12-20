from __future__ import annotations

import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path

from second_brain_mcp.gardening_renderers import canonical_json
from second_brain_mcp.vault import Vault


class GardeningActionPreflightTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "vault"
        (self.root / "wiki" / "ideas").mkdir(parents=True)
        (self.root / "reviews").mkdir()
        (self.root / "reviews" / "inbox.md").write_text("# Review Inbox\n", encoding="utf-8")
        self.candidate = self.root / "wiki" / "ideas" / "overlap.md"
        self.candidate.write_text(
            "---\ntype: idea\ntitle: Overlap\nscope: atlas\nstatus: done\n"
            "trust_zone: canonical\n---\n\nKeep this content.\n",
            encoding="utf-8",
        )
        self.git("init", "-q", "--initial-branch=main")
        self.git("config", "user.name", "Gardening Preflight Test")
        self.git("config", "user.email", "gardening-preflight@example.invalid")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "seed")
        self.vault = Vault(self.root, write_enabled=True, openai_enabled=False)

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", *args], cwd=self.root, check=True, text=True, capture_output=True
        )
        return result.stdout.strip()

    def test_submitted_overlap_is_rejected_before_any_operation_even_if_one_id_is_stale(self) -> None:
        proposal = self.vault.garden_memory(limit=1)["proposals"][0]
        stale = dict(proposal)
        stale["proposal_id"] = "0" * 64
        payload = {key: value for key, value in stale.items() if key != "payload_hash"}
        stale["payload_hash"] = hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
        before = self.candidate.read_bytes()
        head = self.git("rev-parse", "HEAD")

        for suffix, batch in (("valid-first", [proposal, stale]), ("stale-first", [stale, proposal])):
            result = self.vault.apply_gardening(
                proposals=batch, operation_id=f"garden-overlap-{suffix}"
            )

            self.assertEqual([item["outcome"] for item in result["items"]], ["conflict", "conflict"])
            self.assertTrue(
                all(item["conflicts"][0]["reason"] == "overlapping_targets" for item in result["items"])
            )
            self.assertEqual(self.candidate.read_bytes(), before)
            self.assertEqual(self.git("rev-parse", "HEAD"), head)
            self.assertFalse((self.root / "raw" / "memory-operations").exists())


if __name__ == "__main__":
    unittest.main()
