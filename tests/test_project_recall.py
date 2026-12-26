"""Project identity is independent of a wiki page's local labels."""

import hashlib
import json
from dataclasses import replace
from unittest.mock import Mock, patch

from second_brain_mcp import recall_service
from second_brain_mcp.recall_request import RecallRequest
from second_brain_mcp.vault import Vault
from second_brain_mcp.vault_recall_adapter import local_recall_service
from tests.second_brain_test_support import FakeOpenAIClient
from tests.test_personal_records import RecordFixture


CEDAR = "11111111-1111-1111-1111-111111111111"
PINE = "22222222-2222-2222-2222-222222222222"


class ProjectRecallTests(RecordFixture):
    def setUp(self):
        super().setUp()
        self.definition = self.page(
            "projects/cedar", "Cedar", title="Cedar", kind="project", body="Forest plan",
            project_id=CEDAR, entity_kind="project_definition", aliases_json='["Red Cedar","Shared"]',
        )
        self.page(
            "projects/pine", "Pine", title="Pine", kind="project", body="Forest plan",
            project_id=PINE, entity_kind="project_definition", aliases_json='["Shared"]',
        )

    def page(self, name, scope, *owners, title="Orchid", body="Orchid report", kind="decision", **extra):
        path = f"wiki/{name}.md"
        file = self.root / path
        file.parent.mkdir(exist_ok=True, parents=True)
        if owners:
            extra["project_memberships_json"] = json.dumps(
                [{"project_id": pid, "citations": [{"path": path}]} for pid in owners]
            )
        meta = dict(title=title, type=kind, scope=scope, created="2026-01-01", speaker_role="owner", **extra)
        file.write_text("---\n" + "".join(f"{k}: {v}\n" for k, v in meta.items()) + "---\n" + body + "\n")
        return path

    def test_catchup_includes_members_and_their_tasks_but_retains_exact_scope(self):
        child = self.page("child", "Release notes", CEDAR)
        legacy = self.page("legacy", "Red Cedar")
        unrelated = self.page("unrelated", "Cedar", PINE)
        for index, (path, text) in enumerate(((child, "Check bulbs"), (unrelated, "Ignore bulbs"))):
            ref = {"path": path, "expected_content_sha256": hashlib.sha256((self.root / path).read_bytes()).hexdigest()}
            self.call("manage_task", action="create", operation_id=f"attach-{index}",
                      text=text, read_page=ref, basis="user_request")
        self.page("protected", "Release notes", CEDAR, privacy="sensitive")
        self.page("guess", "Cedar/builds")
        result = self.call("project_catchup", project="Red Cedar")
        matches = {x["read_page"]["path"]: x for x in result["evidence"]}
        self.assertEqual(set(matches), {child, legacy, self.definition})
        self.assertEqual(matches[child]["association"], "linked")
        self.assertEqual(matches[child]["scope"], "Release notes")
        self.assertEqual([t["text"] for t in result["open_tasks"]], ["Check bulbs"])
        exact = self.call("project_catchup", project=CEDAR, scope="Cedar")
        self.assertEqual([x["read_page"]["path"] for x in exact["evidence"]], [self.definition])
        self.assertFalse(exact["open_tasks"])

    def test_registered_identity_includes_members_across_labels_and_unique_legacy_scopes(self):
        expected = {
            self.page("child", "Unrelated label", CEDAR),
            self.page("global", "global", CEDAR, PINE),
            self.page("unscoped", "", CEDAR),
            self.page("legacy", "Cedar"),
            self.page("alias", "RED CEDAR"),
        }
        self.page("misleading", "Cedar", PINE)
        self.page("guess", "Cedar/latest")
        self.page("collision", "Shared")
        self.write("decision", "Orchid", value="Unrelated decision")
        for key in (CEDAR, self.definition, "Cedar", "Red Cedar"):
            with self.subTest(key=key):
                result = self.call("recall_context", query="Orchid", project=key, compact=key == CEDAR)
                self.assertEqual({x["path"] for x in result["recommended_context"]}, expected)
                self.assertTrue({x["path"] for x in result["recent_context"]} <= expected | {self.definition})
                self.assertEqual(result["retrieval_selection"]["project_id"], CEDAR)
                self.assertNotIn("personal_context", result)
                self.assertFalse(result.get("attributed_context"))
                self.assertFalse(result.get("attributed_source_context"))
                self.assertIn("project_wiki_only", result["attributed_context_status"]["warnings"])

    def test_global_definition_does_not_claim_all_global_notes(self):
        self.page("projects/cedar", "global", title="Cedar", kind="project", body="Forest plan",
                  project_id=CEDAR, entity_kind="project_definition")
        self.page("unassigned", "global")
        member = self.page("linked", "global", CEDAR)
        result = self.call("recall_context", project=CEDAR, query="Orchid")
        self.assertEqual([x["path"] for x in result["recommended_context"]], [member])

    def test_retry_rechecks_membership_after_a_move_between_discovery_and_ranking(self):
        self.page("old", "QA", CEDAR)
        vault = Vault(self.root)
        original = recall_service._fast_semantic_results
        calls = []

        def move_once(request, *args):
            calls.append(request.project_paths)
            if len(calls) == 1:
                with vault._canonical_mutation_lock():
                    self.page("old", "QA", PINE)
                    self.page("new", "QA", CEDAR)
            return original(request, *args)

        with patch.object(recall_service, "_fast_semantic_results", new=move_once):
            result = vault.recall_context("Orchid", project=CEDAR, include_recent=False, include_semantic=False)
        self.assertEqual(len(calls), 2)
        self.assertEqual([x["path"] for x in result["recommended_context"]], ["wiki/new.md"])

    def test_filters_intersect_and_ordinary_scope_stays_exact(self):
        child = self.page("child", "Prep", CEDAR, tags_json='["grilling"]')
        other = self.page("other", "Prep", PINE, tags_json='["grilling"]')
        self.page("other-tag", "Prep", CEDAR, tags_json='["oven"]')
        self.page("other-scope", "Cedar", CEDAR, tags_json='["grilling"]')
        args = dict(query="Orchid", scope="Prep", tags=["grilling"])
        exact = self.call("recall_context", **args)
        self.assertEqual({x["path"] for x in exact["recommended_context"]}, {child, other})
        filtered = self.call("recall_context", project="Cedar", **args)
        self.assertEqual([x["path"] for x in filtered["recommended_context"]], [child])

    def test_unknown_and_ambiguous_identity_never_fall_back_to_global_recall(self):
        self.page("private", "Other")
        for key in ("", "  ", "Shared", "Nonexistent"):
            with self.subTest(key=key):
                result = self.tool.execute("recall_context", {"query": "Orchid", "project": key})
                self.assertTrue(result.is_error)
                self.assertIn("invalid tool arguments", result.content[0]["text"])

    def test_pr_identity_is_local_to_parent_across_child_scopes(self):
        expected = {self.page(f"review-{i}", label, CEDAR, title="PR 418 review")
                    for i, label in enumerate(("Cedar PR 418", "QA"))}
        self.page("pine", "QA", PINE, title="PR 418 review")
        self.page("wrong", "QA", CEDAR, title="PR 419 review")
        result = self.call("recall_context", project="Cedar", query="Cedar PR 418")
        self.assertEqual({x["path"] for x in result["recommended_context"]}, expected)

    def test_supersession_across_projects_does_not_import_the_successor_or_revive_old_evidence(self):
        self.page("old", "Release", CEDAR, superseded_by='["wiki/new.md"]')
        self.page("new", "Release", PINE, supersedes='["wiki/old.md"]', valid_from="2026-02-01")
        result = self.call("recall_context", project="Cedar", query="Orchid", include_recent=False)
        self.assertFalse(result["recommended_context"] or result["related_context"])

    def test_membership_precedes_lexical_and_semantic_limits(self):
        for i in range(24):
            self.page(f"a{i:02}", "QA", PINE)
        child = self.page("z", "QA", CEDAR)
        vault = Vault(self.root, openai_enabled=True, openai_client=FakeOpenAIClient(),
                      embedding_model="fixture", embedding_dimensions=3)
        vault.reindex_embeddings()
        for mode, query, signal in (("fast", "Orchid", "lexical"), ("balanced", "quartz", "semantic")):
            with self.subTest(mode=mode):
                result = vault.recall_context(query, mode=mode, project="Cedar", page_types=["decision"],
                                              limit=1, include_recent=False)
                self.assertEqual([x["path"] for x in result["recommended_context"]], [child])
                self.assertIn(signal, result["recommended_context"][0]["rank_signals"])

    def test_no_broader_lexical_fallback_if_path_aware_search_is_unavailable(self):
        fallback = Mock(return_value=[{"path": "wiki/unrelated.md"}])
        service = local_recall_service(Vault(self.root))
        service = replace(service, context=replace(service.context, search_eligible=None,
                                                  scoped_search=fallback, search_wiki=fallback))
        for scope in (None, "Cedar"):
            with self.subTest(scope=scope):
                result = service.gather(RecallRequest(
                    query="Orchid", scope=scope, project_id=CEDAR, project_paths=frozenset({self.definition}),
                    include_recent=False, include_derived_signals=False,
                ))
                self.assertEqual(result["lexical"], [])
                self.assertIn("filtered_lexical_unavailable", result["missing_signals"])
                fallback.assert_not_called()
