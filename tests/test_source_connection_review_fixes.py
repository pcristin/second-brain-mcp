from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from second_brain_mcp.source_connections import (
    MAX_NAMED_ENTITIES,
    match_details,
    project_wikilink_references,
)
from second_brain_mcp.vault import Vault


class SourceConnectionReviewFixTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "vault"
        self.root.mkdir()
        self.vault = Vault(self.root, write_enabled=True, openai_enabled=False)
        self.project_path = "wiki/projects/atlas.md"
        self.write_project(
            self.project_path,
            title="Atlas Project",
            scope="atlas migration",
            body="Migration coordinates café climate data.",
        )

    def write_project(
        self,
        path: str,
        *,
        title: str,
        scope: str,
        body: str,
        privacy: str | None = "personal",
        crlf: bool = False,
    ) -> Path:
        lines = [
            "---",
            f"title: {title}",
            "type: project",
            f"scope: {scope}",
            "status: active",
        ]
        if privacy is not None:
            lines.append(f"privacy: {privacy}")
        lines.extend(["trust_zone: canonical", "---", "", f"# {title}", "", body, ""])
        newline = "\r\n" if crlf else "\n"
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(newline.join(lines).encode("utf-8"))
        return target

    def ingest(self, content: str) -> str:
        result = self.vault.ingest_source(
            title="Connection review fixture",
            content=content,
            source_uri="https://example.invalid/review-fixture",
            source_type="note",
        )
        return str(result["raw_path"])

    def test_unknown_and_private_project_privacy_fail_closed_for_both_scans(self) -> None:
        restricted = {
            "wiki/projects/unknown-privacy.md": (
                "privacy: unknown",
                "Cobalt Observatory",
                "cobalt orbit",
                "Private cobalt orbit planning schedule.",
                "Cobalt orbit planning is discussed.",
            ),
            "wiki/projects/private-privacy.md": (
                "privacy: private",
                "Quartz Archive",
                "quartz ember",
                "Private quartz ember planning schedule.",
                "Quartz ember planning is discussed.",
            ),
        }
        for path, (_, title, scope, body, _) in restricted.items():
            privacy = restricted[path][0].split(":", 1)[1].strip()
            self.write_project(path, title=title, scope=scope, body=body, privacy=privacy)

        for path, (_, _, _, private_body, source_text) in restricted.items():
            result = self.vault.connect_source_to_projects(
                self.ingest(source_text), project_paths=[path]
            )
            self.assertEqual(result["connections"], [], path)
            self.assertNotIn(private_body, json.dumps(result), path)

            title = restricted[path][1]
            marked = self.vault.connect_source_to_projects(
                self.ingest(f"[[{path}|{title}]]"), project_paths=[path]
            )
            self.assertEqual(marked["connections"], [], path)

        combined = self.vault.connect_source_to_projects(
            self.ingest("Cobalt orbit planning and quartz ember planning."),
        )
        returned_paths = {item["project_path"] for item in combined["connections"]}
        self.assertFalse(returned_paths.intersection(restricted))
        encoded = json.dumps(combined)
        for _, _, _, private_body, _ in restricted.values():
            self.assertNotIn(private_body, encoded)

    def test_missing_legacy_and_public_privacy_remain_eligible(self) -> None:
        legacy_path = "wiki/projects/legacy-privacy.md"
        public_path = "wiki/projects/public-privacy.md"
        self.write_project(
            legacy_path,
            title="Legacy Comet Project",
            scope="comet signal",
            body="Comet signal analysis.",
            privacy=None,
        )
        self.write_project(
            public_path,
            title="Public Lumen Project",
            scope="lumen archive",
            body="Lumen archive analysis.",
            privacy="public",
        )
        legacy = self.vault.connect_source_to_projects(
            self.ingest("Comet signal analysis is documented."),
            project_paths=[legacy_path],
        )
        public = self.vault.connect_source_to_projects(
            self.ingest("Lumen archive analysis is documented."),
            project_paths=[public_path],
        )
        self.assertEqual(
            [item["project_path"] for item in legacy["connections"]], [legacy_path]
        )
        self.assertEqual(
            [item["project_path"] for item in public["connections"]], [public_path]
        )

    def test_full_crlf_project_frontmatter_preserves_citation_offsets(self) -> None:
        path = "wiki/projects/crlf-atlas.md"
        document = self.write_project(
            path,
            title="Atlas Observation Project",
            scope="satellite telemetry",
            body="Telemetry validates café snowpack observations.",
            crlf=True,
        )
        source_path = self.ingest(
            "Satellite telemetry validates café snowpack observations for the Atlas mission."
        )

        result = self.vault.connect_source_to_projects(source_path, project_paths=[path])

        self.assertEqual(result["status"], "ok")
        connection = result["connections"][0]
        citation = connection["project_citations"][0]
        decoded = document.read_bytes().decode("utf-8")
        self.assertEqual(
            decoded[citation["char_start"] : citation["char_end"]], citation["text"]
        )
        self.assertIn("\r\n", decoded[: citation["char_start"]])
        self.assertIn("\r\n", citation["text"])
        self.assertEqual(
            citation["line_start"], decoded.count("\n", 0, citation["char_start"]) + 1
        )
        self.assertEqual(
            citation["document_sha256"],
            hashlib.sha256(document.read_bytes()).hexdigest(),
        )

    def test_unmarked_capitalization_never_unlocks_single_term_matches(self) -> None:
        path = "wiki/projects/migration.md"
        self.write_project(
            path,
            title="Migration Project",
            scope="migration",
            body="Roadmap for migration workflows.",
        )
        direct_source = "The Migration is a general process discussed here, not the named project."
        direct_project = "Migration Project Roadmap for migration workflows."
        self.assertEqual(match_details(direct_source, direct_project), ([], []))
        for content in (
            "Migration is a general process discussed here, not the named project.",
            direct_source,
            "# Migration\n\nA general process discussed here, not the named project.",
            "The Atlas.",
        ):
            candidate = self.project_path if content == "The Atlas." else path
            result = self.vault.connect_source_to_projects(
                self.ingest(content), project_paths=[candidate]
            )
            self.assertEqual(result["connections"], [], content)

    def test_one_term_requires_exact_path_and_project_title_wikilink(self) -> None:
        path = "wiki/projects/migration.md"
        self.write_project(
            path,
            title="Migration Project",
            scope="migration",
            body="Roadmap for migration workflows.",
        )
        exact = self.vault.connect_source_to_projects(
            self.ingest("See [[wiki/projects/migration.md|Migration Project]]."),
            project_paths=[path],
        )
        self.assertEqual([item["project_path"] for item in exact["connections"]], [path])
        self.assertIn(
            "[[wiki/projects/migration.md|Migration Project]]",
            exact["connections"][0]["source_citations"][0]["text"],
        )
        discovered = self.vault.connect_source_to_projects(
            self.ingest("See [[wiki/projects/migration.md|Migration Project]].")
        )
        self.assertEqual(
            [item["project_path"] for item in discovered["connections"]], [path]
        )

        for content in (
            "[[wiki/projects/migration.md|Migration]]",
            "[[wiki/projects/other.md|Migration Project]]",
            "[[Migration Project]]",
            "[[wiki/projects/migration.md]]",
            "The Migration Project.",
        ):
            result = self.vault.connect_source_to_projects(
                self.ingest(content), project_paths=[path]
            )
            self.assertEqual(result["connections"], [], content)

        missing_target = self.vault.connect_source_to_projects(
            self.ingest("[[wiki/projects/not-present.md|Migration Project]]"),
            project_paths=[path],
        )
        self.assertEqual(missing_target["connections"], [])

        exact_atlas = self.vault.connect_source_to_projects(
            self.ingest("See [[wiki/projects/atlas.md|Atlas Project]]."),
            project_paths=[self.project_path],
        )
        self.assertEqual(len(exact_atlas["connections"]), 1)

    def test_exact_link_ranks_only_an_existing_eligible_candidate(self) -> None:
        for index in range(20):
            self.write_project(
                f"wiki/projects/migration-{index:02d}.md",
                title=f"Migration Overview {index:02d}",
                scope="migration overview",
                body="Migration roadmap.",
            )
        target = "wiki/projects/z-migration.md"
        self.write_project(
            target,
            title="Migration Project",
            scope="migration",
            body="Roadmap for migration workflows.",
        )
        result = self.vault.connect_source_to_projects(
            self.ingest(f"[[{target}|Migration Project]]")
        )
        self.assertEqual(result["coverage"]["project_candidates"], 22)
        self.assertEqual(result["coverage"]["project_summaries_considered"], 20)
        self.assertEqual([item["project_path"] for item in result["connections"]], [target])

    def test_exact_link_passage_survives_bounded_source_selection(self) -> None:
        target = "wiki/projects/migration.md"
        self.write_project(
            target,
            title="Migration Project",
            scope="migration",
            body="Roadmap for migration workflows.",
        )
        unrelated = "Catalog records distant moons outside the primary star system.\n"
        content = unrelated * 1200 + f"[[{target}|Migration Project]]"
        result = self.vault.connect_source_to_projects(
            self.ingest(content), project_paths=[target]
        )
        self.assertEqual(result["coverage"]["mode"], "selected_passages")
        self.assertEqual([item["project_path"] for item in result["connections"]], [target])
        self.assertIn(
            f"[[{target}|Migration Project]]",
            result["connections"][0]["source_citations"][0]["text"],
        )

    def test_explicit_project_link_index_is_bounded(self) -> None:
        links = "\n".join(
            f"[[wiki/projects/project-{index}.md|Project {index}]]"
            for index in range(MAX_NAMED_ENTITIES + 1)
        )
        self.assertEqual(
            len(project_wikilink_references(links)), MAX_NAMED_ENTITIES
        )


if __name__ == "__main__":
    unittest.main()
