import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from second_brain_mcp.claim_extraction import extract_page_intelligence
from second_brain_mcp.claim_store import ClaimStore
from second_brain_mcp.memory_capture import extract_simple_claims
from second_brain_mcp.retrieval import lifecycle_state


def structured_page(valid_until: str) -> str:
    return f"""---
title: Alpha Deployment
type: decision
status: active
privacy: personal
---
# Alpha Deployment
## Structured Claims
```json
[{{"subject":"Alpha deployment","relation":"uses","value":"production","valid_until":"{valid_until}","confidence":0.95}}]
```
"""


def structured_interval_page(valid_from: str = "", valid_until: str = "") -> str:
    claim = {
        "subject": "Alpha deployment",
        "relation": "uses",
        "value": "production",
        "confidence": 0.95,
    }
    if valid_from:
        claim["valid_from"] = valid_from
    if valid_until:
        claim["valid_until"] = valid_until
    return f"""---
title: Alpha Deployment
type: decision
status: active
privacy: personal
---
# Alpha Deployment
## Structured Claims
```json
[{json.dumps(claim)}]
```
"""


class TemporalContradictionTests(unittest.TestCase):
    def test_frontmatter_validity_is_computed_at_query_time(self):
        page = """---
title: Communication Window
type: decision
status: active
privacy: personal
valid_until: 2027-01-01
---
# Communication Window

The user prefers written updates.
"""

        temp = tempfile.TemporaryDirectory()
        store = ClaimStore(Path(temp.name) / "retrieval.sqlite3")
        store.replace_page(
            extract_page_intelligence(
                "wiki/decisions/communication.md",
                page,
            )
        )

        before = store.query(
            path="wiki/decisions/communication.md",
            as_of="2026-12-31",
        )
        after = store.query(
            path="wiki/decisions/communication.md",
            as_of="2027-01-02",
        )

        self.assertEqual(before["claims"][0]["status"], "current")
        self.assertEqual(after["claims"][0]["status"], "historical")
        temp.cleanup()

    def test_structured_claim_validity_rolls_over_without_rebuild(self):
        temp = tempfile.TemporaryDirectory()
        store = ClaimStore(Path(temp.name) / "retrieval.sqlite3")
        store.replace_page(
            extract_page_intelligence(
                "wiki/decisions/alpha.md",
                structured_page("2026-07-20"),
            )
        )

        before = store.query(
            path="wiki/decisions/alpha.md",
            as_of="2026-07-19",
        )
        after = store.query(
            path="wiki/decisions/alpha.md",
            as_of="2026-07-21",
        )

        self.assertEqual(before["claims"][0]["status"], "current")
        self.assertEqual(after["claims"][0]["status"], "historical")
        temp.cleanup()

    def test_only_current_claims_trigger_contradiction_candidates(self):
        temp = tempfile.TemporaryDirectory()
        database = Path(temp.name) / "retrieval.sqlite3"
        store = ClaimStore(database)
        draft_claims = extract_simple_claims(
            "Alpha deployment uses staging."
        )
        store.replace_page(
            extract_page_intelligence(
                "wiki/decisions/alpha.md",
                structured_page("2026-01-01"),
            )
        )

        expired = store.contradiction_candidates(
            draft_claims,
            current_date="2026-07-19",
        )
        store.replace_page(
            extract_page_intelligence(
                "wiki/decisions/alpha.md",
                structured_page("2027-01-01"),
            )
        )
        current = store.contradiction_candidates(
            draft_claims,
            current_date="2026-07-19",
        )

        self.assertEqual(expired, [])
        self.assertEqual(current[0]["path"], "wiki/decisions/alpha.md")
        self.assertIn("currently valid claim", current[0]["reason"])
        temp.cleanup()

    def test_valid_until_is_exclusive_for_claim_queries_and_contradictions(self):
        temp = tempfile.TemporaryDirectory()
        store = ClaimStore(Path(temp.name) / "retrieval.sqlite3")
        store.replace_page(
            extract_page_intelligence(
                "wiki/decisions/alpha.md",
                structured_page("2026-07-20"),
            )
        )
        draft_claims = extract_simple_claims("Alpha deployment uses staging.")

        before = store.query(
            path="wiki/decisions/alpha.md",
            as_of="2026-07-19",
        )
        at_boundary = store.query(
            path="wiki/decisions/alpha.md",
            as_of="2026-07-20",
        )
        self.assertEqual(before["claims"][0]["status"], "current")
        self.assertEqual(at_boundary["claims"][0]["status"], "historical")
        self.assertEqual(
            len(store.contradiction_candidates(draft_claims, current_date="2026-07-19")),
            1,
        )
        self.assertEqual(
            store.contradiction_candidates(draft_claims, current_date="2026-07-20"),
            [],
        )

        today = datetime.now(timezone.utc).date().isoformat()
        self.assertTrue(lifecycle_state({"valid_until": today})["historical"])
        temp.cleanup()

    def test_timestamp_bounds_use_inclusive_start_exclusive_end_instants(self):
        temp = tempfile.TemporaryDirectory()
        store = ClaimStore(Path(temp.name) / "retrieval.sqlite3")
        draft_claims = extract_simple_claims("Alpha deployment uses staging.")
        timestamp = "2026-07-20T00:00:00Z"
        offset_equivalent = "2026-07-19T19:00:00-05:00"

        for path, valid_from, valid_until in (
            ("wiki/decisions/start-utc.md", timestamp, ""),
            ("wiki/decisions/start-offset.md", offset_equivalent, ""),
            ("wiki/decisions/end-utc.md", "", timestamp),
            ("wiki/decisions/end-offset.md", "", offset_equivalent),
        ):
            store.replace_page(
                extract_page_intelligence(
                    path,
                    structured_interval_page(valid_from, valid_until),
                )
            )

        candidates = store.contradiction_candidates(
            draft_claims,
            current_date="2026-07-20",
        )

        self.assertEqual(
            {item["path"] for item in candidates},
            {"wiki/decisions/start-utc.md", "wiki/decisions/start-offset.md"},
        )
        temp.cleanup()

    def test_timestamp_reference_and_offset_bounds_compare_as_utc_instants(self):
        temp = tempfile.TemporaryDirectory()
        store = ClaimStore(Path(temp.name) / "retrieval.sqlite3")
        draft_claims = extract_simple_claims("Alpha deployment uses staging.")
        start = "2026-07-20T14:00:00Z"
        end = "2026-07-20T16:00:00Z"
        store.replace_page(
            extract_page_intelligence(
                "wiki/decisions/active-at-three.md",
                structured_interval_page(start, end),
            )
        )

        candidates = store.contradiction_candidates(
            draft_claims,
            current_date="2026-07-20T10:00:00-05:00",
        )

        self.assertEqual(
            [item["path"] for item in candidates],
            ["wiki/decisions/active-at-three.md"],
        )
        temp.cleanup()


if __name__ == "__main__":
    unittest.main()
