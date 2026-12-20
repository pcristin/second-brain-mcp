import sqlite3
import tempfile
import unittest
from pathlib import Path

from second_brain_mcp.claim_extraction import extract_page_intelligence
from second_brain_mcp.claim_store import ClaimStore
from second_brain_mcp.entity_resolution import normalize_entity_key


PAGE = """---
title: Travel Preferences
type: person
status: active
privacy: personal
created: 2026-07-19
updated: 2026-07-19
valid_from: 2026-07-01
observed_at: 2026-07-19T10:00:00+00:00
speaker: user
speaker_role: owner
scope: personal
trust_zone: protected
retention: permanent
sources: []
confidence: high
review_required: false
---

# Travel Preferences

Related: [[Wiki Index]] and [[Summer Trip]].

The user prefers window seats.

## Structured Claims

```json
[
  {
    "subject": "user",
    "relation": "avoids",
    "value": "red-eye flights",
    "confidence": 0.9,
    "valid_from": "2026-07-01",
    "scope": "personal"
  }
]
```
"""


class ClaimIntelligenceTests(unittest.TestCase):
    def test_duration_retention_is_preserved_in_page_intelligence(self):
        page = PAGE.replace("retention: permanent", "retention: 30d")

        intelligence = extract_page_intelligence(
            "wiki/logs/travel-preferences.md",
            page,
        )

        self.assertEqual(intelligence.retention, "30d")

    def test_extracts_temporal_claim_provenance_and_typed_wikilinks(self):
        intelligence = extract_page_intelligence(
            "wiki/people/travel-preferences.md",
            PAGE,
        )

        claims = {(claim.subject, claim.relation, claim.value): claim for claim in intelligence.claims}
        self.assertIn(("user", "prefers", "window seats"), claims)
        self.assertIn(("user", "avoids", "red-eye flights"), claims)
        preference = claims[("user", "prefers", "window seats")]
        self.assertEqual(preference.valid_from, "2026-07-01")
        self.assertEqual(preference.observed_at, "2026-07-19T10:00:00+00:00")
        self.assertEqual(preference.scope, "personal")
        self.assertEqual(preference.status, "current")
        provenance = intelligence.provenance[preference.claim_id]
        self.assertEqual(provenance.speaker, "user")
        self.assertEqual(provenance.speaker_role, "owner")
        self.assertEqual(provenance.extraction_activity, "deterministic:sentence")
        relations = {(edge.relation, edge.target_name) for edge in intelligence.relationships}
        self.assertIn(("references", "Wiki Index"), relations)
        self.assertIn(("references", "Summer Trip"), relations)

    def test_entity_keys_resolve_case_punctuation_and_spacing(self):
        self.assertEqual(
            normalize_entity_key("  Summer-Trip! "),
            normalize_entity_key("summer trip"),
        )

    def test_claim_store_replaces_page_and_queries_history_and_lineage(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ClaimStore(Path(temp) / "retrieval.sqlite3")
            first = extract_page_intelligence(
                "wiki/people/travel-preferences.md",
                PAGE,
            )
            store.replace_page(first)

            current = store.query(subject="user", relation="prefers")
            self.assertEqual(len(current["claims"]), 1)
            self.assertEqual(current["claims"][0]["value"], "window seats")
            self.assertEqual(
                current["claims"][0]["speaker_role"],
                "owner",
            )
            edges = store.query(entity="Summer Trip")["relationships"]
            self.assertTrue(any(edge["relation"] == "references" for edge in edges))

            changed = PAGE.replace("window seats", "aisle seats")
            store.replace_page(
                extract_page_intelligence(
                    "wiki/people/travel-preferences.md",
                    changed,
                )
            )
            values = {
                claim["value"]
                for claim in store.query(subject="user", relation="prefers")["claims"]
            }
            self.assertEqual(values, {"aisle seats"})

    def test_sidecar_schema_contains_claim_provenance_alias_and_edge_tables(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "retrieval.sqlite3"
            store = ClaimStore(path)
            store.ensure_schema()
            with sqlite3.connect(path) as conn:
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
            self.assertTrue(
                {
                    "memory_claims",
                    "claim_provenance",
                    "memory_entities",
                    "entity_aliases",
                    "memory_edges",
                    "memory_lifecycle_events",
                    "memory_tombstones",
                }.issubset(tables)
            )

    def test_coverage_reports_trust_and_temporal_usage(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ClaimStore(Path(temp) / "retrieval.sqlite3")
            store.replace_page(
                extract_page_intelligence(
                    "wiki/people/travel-preferences.md",
                    PAGE,
                )
            )

            coverage = store.coverage()

            self.assertGreaterEqual(coverage["claims"], 2)
            self.assertGreaterEqual(coverage["entities"], 3)
            self.assertGreaterEqual(coverage["typed_edges"], 2)
            self.assertEqual(coverage["trust_zones"]["protected"], 1)
            self.assertGreaterEqual(coverage["temporal_claims"], 2)


if __name__ == "__main__":
    unittest.main()
