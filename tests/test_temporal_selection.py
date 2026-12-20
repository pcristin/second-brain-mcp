from __future__ import annotations

import unittest

from second_brain_mcp.temporal_selection import (
    expand_temporal_chain,
    select_current,
)


def candidate(
    path: str,
    *,
    scope: str = "atlas",
    content: str = "A fact.",
    valid_from: str = "",
    valid_until: str = "",
    supersedes: object = (),
    superseded_by: object = (),
    status: str = "active",
    trust_zone: str = "canonical",
    claims: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "path": path,
        "scope": scope,
        "content": content,
        "valid_from": valid_from,
        "valid_until": valid_until,
        "supersedes": supersedes,
        "superseded_by": superseded_by,
        "status": status,
        "trust_zone": trust_zone,
        "confidence": "high",
        "claims": claims or [],
    }


def structured_claim(value: str, *, scope: str = "atlas") -> dict[str, object]:
    return {
        "subject": "Atlas deployment",
        "relation": "uses",
        "value": value,
        "scope": scope,
        "confidence": 0.95,
        "extraction_activity": "deterministic:structured_block",
    }


class TemporalSelectionTests(unittest.TestCase):
    def test_unbounded_current_candidate_warns_with_path(self) -> None:
        legacy = candidate("wiki/legacy.md")

        result = select_current([legacy], as_of="2026-09-23", scope="atlas")

        self.assertEqual([item["path"] for item in result["current"]], [legacy["path"]])
        self.assertIn("missing_temporal_bounds:wiki/legacy.md", result["warnings"])

    def test_future_successor_takes_over_at_inclusive_start_exclusive_end(self) -> None:
        old = candidate(
            "wiki/old.md",
            content="uses A",
            valid_from="2026-01-01",
            valid_until="2026-10-01",
            superseded_by=["wiki/new.md"],
            claims=[structured_claim("A")],
        )
        new = candidate(
            "wiki/new.md",
            content="uses B",
            valid_from="2026-10-01",
            supersedes=[old["path"]],
            claims=[structured_claim("B")],
        )

        before = select_current([old, new], as_of="2026-09-23", scope="atlas")
        at_boundary = select_current([old, new], as_of="2026-10-01", scope="atlas")

        self.assertEqual([item["path"] for item in before["current"]], [old["path"]])
        self.assertEqual([item["path"] for item in at_boundary["current"]], [new["path"]])
        self.assertEqual([item["path"] for item in at_boundary["historical"]], [old["path"]])

    def test_datetime_offsets_and_naive_values_normalize_to_utc(self) -> None:
        old = candidate(
            "wiki/old.md",
            valid_until="2026-10-01T00:00:00",
        )
        new = candidate(
            "wiki/new.md",
            valid_from="2026-10-01T00:00:00Z",
        )

        before = select_current(
            [old, new],
            as_of="2026-10-01T00:30:00+01:00",
            scope="atlas",
        )
        at_boundary = select_current(
            [old, new],
            as_of="2026-10-01T00:00:00Z",
            scope="atlas",
        )

        self.assertEqual([item["path"] for item in before["current"]], [old["path"]])
        self.assertEqual([item["path"] for item in at_boundary["current"]], [new["path"]])

    def test_empty_bounds_are_unbounded_and_invalid_timestamps_are_rejected(self) -> None:
        legacy = candidate("wiki/legacy.md")
        result = select_current([legacy], as_of="2026-09-23", scope="atlas")
        self.assertEqual([item["path"] for item in result["current"]], [legacy["path"]])

        with self.assertRaises(ValueError):
            select_current([candidate("wiki/bad.md", valid_from="tomorrow")],
                           as_of="2026-09-23", scope="atlas")
        with self.assertRaises(ValueError):
            select_current([legacy], as_of="2026-09-23T10:00:00+25:00", scope="atlas")

    def test_explicit_current_conflicts_keep_both_candidates_and_group_values(self) -> None:
        left = candidate("wiki/left.md", claims=[structured_claim("A")])
        right = candidate("wiki/right.md", claims=[structured_claim("B")])

        result = select_current([left, right], as_of="2026-09-23", scope="atlas")

        self.assertEqual(
            {item["path"] for item in result["current"]},
            {"wiki/left.md", "wiki/right.md"},
        )
        self.assertEqual(len(result["conflicts"]), 1)
        conflict = result["conflicts"][0]
        self.assertEqual((conflict["subject"], conflict["relation"], conflict["scope"]),
                         ("Atlas deployment", "uses", "atlas"))
        self.assertEqual(
            {path for item in conflict["values"] for path in item["paths"]},
            {"wiki/left.md", "wiki/right.md"},
        )

    def test_scope_and_unstructured_claims_do_not_create_conflicts(self) -> None:
        atlas = candidate("wiki/atlas.md", claims=[structured_claim("A")])
        other_scope = candidate(
            "wiki/other.md",
            scope="nebula",
            claims=[structured_claim("B", scope="nebula")],
        )
        uncertain = candidate(
            "wiki/uncertain.md",
            claims=[{
                **structured_claim("C"),
                "extraction_activity": "deterministic:sentence",
            }],
        )

        scoped = select_current(
            [atlas, other_scope, uncertain], as_of="2026-09-23", scope="atlas"
        )
        all_scopes = select_current(
            [atlas, other_scope, uncertain], as_of="2026-09-23", scope=""
        )

        self.assertEqual(
            {item["path"] for item in scoped["current"]},
            {"wiki/atlas.md", "wiki/uncertain.md"},
        )
        self.assertEqual(scoped["conflicts"], [])
        self.assertEqual(all_scopes["conflicts"], [])

    def test_explicit_claim_intervals_use_the_same_exclusive_end_boundary(self) -> None:
        still_current = candidate(
            "wiki/still-current.md",
            claims=[structured_claim("amber")],
        )
        expired_claim = structured_claim("cobalt")
        expired_claim["valid_until"] = "2026-10-01"
        also_current = candidate(
            "wiki/also-current.md",
            claims=[expired_claim],
        )

        before = select_current(
            [still_current, also_current], as_of="2026-09-30", scope="atlas"
        )
        at_boundary = select_current(
            [still_current, also_current], as_of="2026-10-01", scope="atlas"
        )

        self.assertEqual(len(before["conflicts"]), 1)
        self.assertEqual(at_boundary["conflicts"], [])

    def test_archived_retracted_and_untrusted_successors_cannot_hide_canonical_pages(self) -> None:
        canonical = candidate("wiki/canonical.md", claims=[structured_claim("A")])
        archived = candidate("wiki/archived.md", status="archived")
        retracted = candidate("wiki/retracted.md", status="retracted")
        external = candidate(
            "wiki/sources/external.md",
            trust_zone="external",
            supersedes=[canonical["path"]],
        )
        protected = candidate(
            "wiki/protected.md",
            trust_zone="protected",
            supersedes=[canonical["path"]],
        )

        result = select_current(
            [canonical, archived, retracted, external, protected],
            as_of="2026-09-23",
            scope="atlas",
        )

        self.assertIn("wiki/canonical.md", {item["path"] for item in result["current"]})
        self.assertNotIn("wiki/archived.md", {item["path"] for item in result["current"]})
        self.assertNotIn("wiki/retracted.md", {item["path"] for item in result["current"]})
        self.assertIn("wiki/sources/external.md", {item["path"] for item in result["current"]})
        self.assertIn("wiki/protected.md", {item["path"] for item in result["current"]})
        self.assertTrue(any("untrusted_supersession" in warning for warning in result["warnings"]))

    def test_archived_successor_does_not_infer_predecessor_end(self) -> None:
        predecessor = candidate(
            "wiki/routing.md",
            valid_from="2026-01-01",
            superseded_by=["wiki/replacement.md"],
        )
        archived_successor = candidate(
            "wiki/replacement.md",
            status="archived",
            valid_from="2026-10-01",
            supersedes=["wiki/routing.md"],
        )

        result = select_current(
            [predecessor, archived_successor],
            as_of="2026-10-15",
            scope="atlas",
        )

        self.assertEqual(
            [item["path"] for item in result["current"]],
            ["wiki/routing.md"],
        )
        self.assertEqual(
            [(item["path"], item["temporal_state"]) for item in result["historical"]],
            [("wiki/replacement.md", "archived")],
        )

        active_successor = candidate(
            "wiki/replacement.md",
            valid_from="2026-10-01",
            supersedes=["wiki/routing.md"],
        )
        before_transition = select_current(
            [predecessor, active_successor],
            as_of="2026-09-30",
            scope="atlas",
        )
        at_transition = select_current(
            [predecessor, active_successor],
            as_of="2026-10-01",
            scope="atlas",
        )
        self.assertEqual(
            [item["path"] for item in before_transition["current"]],
            ["wiki/routing.md"],
        )
        self.assertEqual(
            [item["path"] for item in at_transition["current"]],
            ["wiki/replacement.md"],
        )

    def test_legacy_scalar_links_are_normalized_and_missing_transition_dates_warn(self) -> None:
        old = candidate(
            "wiki/old.md",
            valid_until="",
            superseded_by="wiki/new.md",
        )
        new = candidate(
            "wiki/new.md",
            valid_from="",
            supersedes="wiki/old.md",
        )

        result = select_current([old, new], as_of="2026-09-23", scope="atlas")

        self.assertEqual(
            {item["path"] for item in result["current"]},
            {"wiki/old.md", "wiki/new.md"},
        )
        self.assertTrue(any("missing_transition_date" in warning for warning in result["warnings"]))
        self.assertIsInstance(result["current"][0]["supersedes"], list)

    def test_explicit_link_expansion_fetches_historical_predecessor(self) -> None:
        new = candidate("wiki/new.md", supersedes=["wiki/old.md"])
        old = candidate("wiki/old.md", superseded_by=["wiki/new.md"])
        fetched: list[str] = []

        expanded, warnings = expand_temporal_chain(
            [new],
            lambda path: fetched.append(path) or (old if path == "wiki/old.md" else None),
        )

        self.assertEqual({item["path"] for item in expanded}, {"wiki/new.md", "wiki/old.md"})
        self.assertEqual(fetched, ["wiki/old.md"])
        self.assertEqual(warnings, [])

    def test_explicit_link_expansion_reports_missing_cycles_and_stops_at_64_nodes(self) -> None:
        first = candidate("wiki/a.md", superseded_by=["wiki/missing.md", "wiki/b.md"])
        second = candidate("wiki/b.md", superseded_by=["wiki/a.md"])
        by_path = {"wiki/a.md": first, "wiki/b.md": second}

        expanded, warnings = expand_temporal_chain(
            [first], lambda path: by_path.get(path)
        )
        self.assertEqual({item["path"] for item in expanded}, {"wiki/a.md", "wiki/b.md"})
        self.assertTrue(any("missing_link_target" in warning for warning in warnings))
        cyclic = select_current(expanded, as_of="2026-09-23", scope="atlas")
        self.assertTrue(any("cycle" in warning for warning in cyclic["warnings"]))

        chain = []
        for index in range(70):
            following = [f"wiki/{index + 1}.md"] if index < 69 else []
            chain.append(candidate(f"wiki/{index}.md", superseded_by=following))
        chain_by_path = {item["path"]: item for item in chain}
        bounded, bounded_warnings = expand_temporal_chain(
            [chain[0]], lambda path: chain_by_path.get(path)
        )
        self.assertEqual(len(bounded), 64)
        self.assertTrue(any("traversal_limit" in warning for warning in bounded_warnings))


if __name__ == "__main__":
    unittest.main()
