from __future__ import annotations

import hashlib

try:
    from .second_brain_test_support import *
    from .test_project_briefing import structured_claim_page, write_page
except ImportError:
    from second_brain_test_support import *
    from test_project_briefing import structured_claim_page, write_page


class ProjectBriefingTemporalChangeTests(VaultTestCase):
    def assert_citations_roundtrip(self, root, result) -> None:
        citations = {item["id"]: item for item in result["citations"]}
        for item in result["changes"]:
            self.assertTrue(item["citation_ids"])
            self.assertLessEqual(set(item["citation_ids"]), set(citations))
        for citation in citations.values():
            raw = (root / citation["path"]).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), citation["content_sha256"])
            lines = raw.decode("utf-8").splitlines(keepends=True)
            self.assertEqual(
                citation["excerpt"],
                "".join(lines[citation["line_start"] - 1:citation["line_end"]]),
            )

    def test_comparison_reports_ending_and_both_boundaries_with_direction(self) -> None:
        from second_brain_mcp.server import Vault

        _temp, root = self.make_root()
        write_page(
            root,
            "wiki/projects/atlas.md",
            title="Atlas",
            page_type="project",
            scope="atlas",
        )
        structured_claim_page(
            root,
            "wiki/decisions/end-only.md",
            title="Ended decision",
            scope="atlas",
            subject="Atlas retention",
            relation="uses",
            value="retention-v1",
            valid_from="2026-01-01",
            valid_until="2026-10-01",
        )
        structured_claim_page(
            root,
            "wiki/decisions/both-boundaries.md",
            title="Short decision",
            scope="atlas",
            subject="Atlas cache",
            relation="uses",
            value="cache-v2",
            valid_from="2026-09-20",
            valid_until="2026-10-10",
        )

        result = Vault(root).project_briefing(
            "atlas",
            since="2026-09-15",
            as_of="2026-10-15",
        )
        citations = {item["id"]: item for item in result["citations"]}
        events = [
            (
                citations[item["citation_ids"][0]]["path"],
                item["kind"],
                item["effective_at"],
                item["text"],
            )
            for item in result["changes"]
        ]

        self.assertEqual(
            {(path, kind, effective_at) for path, kind, effective_at, _text in events},
            {
                ("wiki/decisions/end-only.md", "claim_ended", "2026-10-01"),
                ("wiki/decisions/both-boundaries.md", "claim_started", "2026-09-20"),
                ("wiki/decisions/both-boundaries.md", "claim_ended", "2026-10-10"),
            },
        )
        self.assertTrue(all("retention-v1" in text or "cache-v2" in text for *_, text in events))
        self.assert_citations_roundtrip(root, result)

    def test_public_briefing_reports_unbounded_temporal_uncertainty(self) -> None:
        from second_brain_mcp.server import Vault

        _temp, root = self.make_root()
        write_page(
            root,
            "wiki/projects/atlas.md",
            title="Atlas",
            page_type="project",
            scope="atlas",
        )
        structured_claim_page(
            root,
            "wiki/decisions/legacy.md",
            title="Legacy decision",
            scope="atlas",
            subject="Atlas router",
            relation="uses",
            value="legacy",
        )

        result = Vault(root).project_briefing("atlas", as_of="2026-09-24")

        self.assertIn(
            "missing_temporal_bounds:wiki/decisions/legacy.md",
            result["warnings"],
        )

    def test_exact_project_expands_only_trusted_same_scope_temporal_chain(self) -> None:
        import json

        from second_brain_mcp.server import Vault

        old_path = "wiki/decisions/old.md"
        new_path = "wiki/decisions/new.md"
        unrelated_path = "wiki/decisions/unrelated.md"
        wrong_scope_path = "wiki/decisions/wrong-scope.md"
        reviewed_path = "wiki/decisions/reviewed.md"
        protected_path = "wiki/people/protected.md"
        external_path = "wiki/sources/external.md"
        for old_until in ("", "2026-08-01"):
            with self.subTest(old_until=old_until):
                _temp, root = self.make_root()
                write_page(
                    root,
                    "wiki/projects/atlas.md",
                    title="Atlas Core",
                    page_type="project",
                    scope="atlas",
                    body=f"See [[{old_path}]].\n",
                )
                write_page(
                    root,
                    "wiki/projects/atlas-copy.md",
                    title="Atlas Copy",
                    page_type="project",
                    scope="atlas",
                )
                old_claim = [{
                    "subject": "Atlas router",
                    "relation": "uses",
                    "value": "old",
                }]
                old_extra = (
                    "superseded_by:\n"
                    f"  - {new_path}\n"
                    f"  - {reviewed_path}\n"
                    f"  - {wrong_scope_path}\n"
                    f"  - {protected_path}\n"
                    f"  - {external_path}\n"
                    "  - wiki/../invalid.md"
                )
                if old_until:
                    old_extra += f"\nvalid_until: {old_until}"
                write_page(
                    root,
                    old_path,
                    title="Old decision",
                    page_type="decision",
                    scope="atlas",
                    extra=old_extra,
                    body="## Structured Claims\n```json\n"
                    + json.dumps(old_claim)
                    + "\n```\n",
                )
                write_page(
                    root,
                    new_path,
                    title="New decision",
                    page_type="decision",
                    scope="atlas",
                    extra=f"valid_from: 2026-08-01\nsupersedes: {old_path}",
                    body="## Structured Claims\n```json\n"
                    + json.dumps([{
                        "subject": "Atlas router",
                        "relation": "uses",
                        "value": "new",
                    }])
                    + "\n```\n",
                )
                structured_claim_page(
                    root,
                    unrelated_path,
                    title="Unrelated same-scope decision",
                    scope="atlas",
                    subject="Atlas router",
                    relation="uses",
                    value="unrelated",
                )
                structured_claim_page(
                    root,
                    wrong_scope_path,
                    title="Wrong-scope decision",
                    scope="elsewhere",
                    subject="Atlas router",
                    relation="uses",
                    value="wrong-scope-leak",
                )
                write_page(
                    root,
                    reviewed_path,
                    title="Reviewed decision",
                    page_type="decision",
                    scope="atlas",
                    extra="trust_zone: reviewed\nvalid_from: 2026-08-01",
                    body="## Structured Claims\n```json\n"
                    + json.dumps([{
                        "subject": "Atlas storage",
                        "relation": "uses",
                        "value": "reviewed-chain",
                    }])
                    + "\n```\n",
                )
                write_page(
                    root,
                    protected_path,
                    title="Protected person",
                    page_type="person",
                    scope="atlas",
                    body="- [ ] protected-chain-leak\n",
                )
                write_page(
                    root,
                    external_path,
                    title="External decision",
                    page_type="decision",
                    scope="atlas",
                    extra='source_uri: "https://example.invalid/source"',
                    body="- [ ] external-chain-leak\n",
                )

                vault = Vault(root)
                before = vault.project_briefing(
                    "wiki/projects/atlas.md", as_of="2026-07-31"
                )
                boundary = vault.project_briefing(
                    "wiki/projects/atlas.md", as_of="2026-08-01"
                )
                before_text = " ".join(
                    item["text"] for item in before["current_decisions"]
                )
                boundary_text = " ".join(
                    item["text"] for item in boundary["current_decisions"]
                )

                self.assertNotIn('"value": "new"', before_text)
                self.assertIn('"value": "new"', boundary_text)
                self.assertIn('"value": "reviewed-chain"', boundary_text)
                self.assertNotIn('"value": "old"', boundary_text)
                self.assertNotIn("unrelated", before_text + boundary_text)
                boundary_json = json.dumps(boundary, ensure_ascii=False)
                self.assertNotIn("wrong-scope-leak", boundary_json)
                self.assertNotIn("protected-chain-leak", boundary_json)
                self.assertNotIn("external-chain-leak", boundary_json)
                self.assertIn("ambiguous_scope", boundary["warnings"])
                self.assertIn(
                    "invalid_link_target:wiki/../invalid.md",
                    boundary["warnings"],
                )
                if old_until:
                    history = vault.project_briefing(
                        "wiki/projects/atlas.md",
                        since="2026-07-01",
                        as_of="2026-08-01",
                    )
                    citations = {item["id"]: item for item in history["citations"]}
                    ended_paths = {
                        citations[citation_id]["path"]
                        for item in history["changes"]
                        for citation_id in item["citation_ids"]
                        if item["kind"] == "claim_ended"
                    }
                    self.assertIn(old_path, ended_paths)
