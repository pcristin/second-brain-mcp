"""Project-bound connections, exercised through dispatch and real Git mutations."""
from __future__ import annotations

import hashlib
import json
import subprocess
import unittest
from unittest.mock import patch

from second_brain_mcp.frontmatter import parse_frontmatter
from second_brain_mcp.project_catalog import page_memberships, resolve_recall_project
from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault
from tests import test_vault_updates as updates
from tests.test_oauth_project import CEDAR, PINE


def membership(pid):
    return {"project_id": pid, "citations": []}


class ProjectWriteTests(unittest.TestCase):
    def setUp(self):
        self.root, _, _ = updates.VaultUpdateTests.make_git_root(self)
        self.page("cedar", "Cedar", entity_kind="project_definition", project_id=CEDAR,
                  aliases_json=json.dumps(["Red Cedar"]))
        self.page("pine", "Pine", entity_kind="project_definition", project_id=PINE)
        self.page("local", "Orchid QA", [CEDAR])
        self.page("foreign", "Orchid QA", [PINE])
        self.page("legacy", "Red Cedar")
        self.page("wrong", "Cedar", [PINE])
        self.page("shared", "Cedar", [CEDAR, PINE])
        self.page("broken", "Cedar", project_memberships_json="not-json")
        self.commit()
        self.vault = Vault(self.root, write_enabled=True)
        self.executor = ToolExecutor(self.vault)

    def page(self, name, scope, projects=None, **metadata):
        if projects is not None:
            metadata["project_memberships_json"] = json.dumps([membership(p) for p in projects])
        text = f"---\ntitle: {name}\ntype: concept\nscope: {scope}\n"
        text += "".join(f"{k}: {v}\n" for k, v in metadata.items())
        (self.root / "wiki" / f"{name}.md").write_text(text + "---\nOld report.\n")

    def commit(self):
        subprocess.run(["git", "add", "wiki"], cwd=self.root, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "fixtures"], cwd=self.root, check=True, capture_output=True)

    def run_tool(self, name, args, project=CEDAR):
        return self.executor.execute(name, args, default_project=project)

    def ok(self, name, args, project=CEDAR):
        result = self.run_tool(name, args, project)
        self.assertFalse(result.is_error, result.content)
        return result.structured_content

    def denied(self, name, args, project=CEDAR):
        result = self.run_tool(name, args, project)
        self.assertTrue(result.is_error, name)
        self.assertIn("project_write_denied", result.content[0]["text"])

    def meta(self, path):
        return parse_frontmatter((self.root / path).read_text())

    def assert_link(self, path, pid=CEDAR):
        self.assertEqual([item["project_id"] for item in page_memberships(self.meta(path))], [pid])

    def update(self, *names, scope="Orchid QA", **kwargs):
        paths = [f"wiki/{name}.md" for name in names]
        return dict(operation_id="revise-orchid", title="Orchid results", scope=scope,
                    effective_at="2035-01-01", content="We chose blue.", reason="Correct the result.",
                    previous_paths=paths, expected_hashes={
                        p: hashlib.sha256((self.root / p).read_bytes()).hexdigest() for p in paths
                    }, **kwargs)

    def test_save_links_parent_inside_commit_and_retry_does_not_cross_projects(self):
        args = {"title": "Petal notes", "content": "Count the blue petals.", "scope": "Orchid QA"}
        first = self.ok("save_memory", args)
        self.assertTrue(first["commit"]["committed"])
        self.assert_link(first["path"])
        self.assertEqual(self.meta(first["path"])["scope"], "Orchid QA")
        self.assertEqual(self.ok("save_memory", args)["duplicate_of"], first["path"])
        second = self.ok("save_memory", args, PINE)
        self.assertNotEqual(first["path"], second["path"])
        self.assert_link(second["path"], PINE)
        self.assertNotIn(second["path"], resolve_recall_project(self.root, CEDAR)[1])
        for path in (first["path"], second["path"]):
            self.assertEqual((self.root / path).read_bytes(), subprocess.check_output(
                ["git", "show", "HEAD:" + path], cwd=self.root))
        self.assertEqual(args["scope"], "Orchid QA")
        self.assertNotIn("project_memberships_json", self.meta(self.ok("save_memory", args, None)["path"]))

    def test_manual_scope_cannot_override_approval_and_invalid_grants_fail_closed(self):
        args = {"title": "Seed packets", "content": "Sort by height."}
        self.denied("save_memory", {**args, "scope": "Pine"})
        self.denied("save_memory", args, "Cedar")
        self.assertTrue(self.run_tool("save_memory", {**args, "project_id": PINE}).is_error)
        result = self.ok("save_memory", args)
        self.assertEqual(self.meta(result["path"])["scope"], "Cedar")
        self.assert_link(result["path"])
        self.page("cedar", "Cedar")
        self.denied("save_memory", args)
        self.denied("update_memory", self.update("local"))

    def test_update_checks_every_predecessor_even_with_matching_or_overridden_scope(self):
        before = {p: p.read_bytes() for p in (self.root / "wiki").rglob("*.md")}
        for names in (("foreign",), ("local", "foreign"), ("wrong",), ("shared",),
                      ("broken",), ("topic",), ("cedar",)):
            with self.subTest(names=names):
                self.denied("update_memory", self.update(*names, allow_cross_scope=True))
        self.denied("update_memory", self.update("local", scope="Pine", allow_cross_scope=True))
        self.assertEqual(before, {p: p.read_bytes() for p in (self.root / "wiki").rglob("*.md")})

    def test_successor_inherits_or_adds_membership_and_replay_stays_bound(self):
        for name, scope in (("legacy", "Red Cedar"), ("local", "Orchid QA")):
            args = self.update(name, scope=scope)
            args["operation_id"] += "-" + name
            result = self.ok("update_memory", args)
            self.assertEqual(result["outcome"], "applied")
            self.assert_link(result["path"])
            self.assertEqual(self.ok("update_memory", args)["outcome"], "already_applied")
            self.denied("update_memory", args, PINE)

    def test_recheck_inside_transaction_if_definition_changes_after_snapshot(self):
        from second_brain_mcp import memory_operations
        apply = memory_operations.apply_operation
        def drop_parent(*args, **kwargs):
            self.page("cedar", "Cedar")
            return apply(*args, **kwargs)
        before = (self.root / "wiki/local.md").read_bytes()
        with patch.object(memory_operations, "apply_operation", side_effect=drop_parent):
            self.denied("update_memory", self.update("local"))
        self.assertEqual((self.root / "wiki/local.md").read_bytes(), before)

    def test_owner_can_confirm_a_committed_pre_upgrade_update_without_writing_again(self):
        from second_brain_mcp import memory_operations
        original = memory_operations.apply_operation
        def old_manifest(*args, **kwargs):
            kwargs["metadata"].pop("intent_version", None)
            return original(*args, **kwargs)
        args = self.update("local")
        with patch.object(memory_operations, "apply_operation", side_effect=old_manifest):
            first = self.ok("update_memory", args, None)
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root)
        confirmed = self.ok("update_memory", args)
        self.assertEqual(confirmed["outcome"], "already_applied")
        self.assertEqual(confirmed["path"], first["path"])
        self.assertEqual(self.ok("update_memory", {**args, "content": "Another report."})["outcome"], "conflict")
        self.denied("update_memory", args, PINE)
        self.assertEqual(subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root), head)

    def test_scoped_retry_does_not_adopt_an_unrestricted_new_update(self):
        args = self.update("local")
        self.assertEqual(self.ok("update_memory", args, None)["outcome"], "applied")
        self.assertEqual(self.ok("update_memory", args)["outcome"], "conflict")

    def test_lifecycle_and_unbounded_writes(self):
        args = {"path": "wiki/foreign.md", "reason": "Old draft."}
        for name in ("forget_memory", "retract_memory", "restore_memory"):
            self.denied(name, args)
        self.denied("undo_memory_operation", {"operation_id": "one", "undo_id": "two", "reason": "Undo."})
        self.denied("register_project", {"operation_id": "new", "name": "Maple", "expected_hashes": {}})
        args["path"] = "wiki/local.md"
        self.ok("retract_memory", args)
        self.denied("restore_memory", args, PINE)
        self.ok("restore_memory", args)
        self.assert_link(args["path"])

    def test_source_and_capture_keep_membership_on_disk_and_in_duplicate_identity(self):
        args = {"purpose": "record", "content": "Sunlight observations.", "scope": "Field work"}
        capture = self.ok("capture_memory", args)
        self.assert_link(capture["path"])
        self.assertEqual(capture["path"], self.ok("capture_memory", args)["path"])
        self.assertNotEqual(capture["path"], self.ok("capture_memory", args, PINE)["path"])
        source = self.ok("ingest_source", {"title": "Water", "content": "The garden needs water."})
        for key in ("raw_path", "summary_path"):
            self.assert_link(source[key])
            self.assertEqual(self.meta(source[key])["scope"], "Cedar")

    def test_structured_writes_are_bound_to_unique_owner_and_live_record(self):
        create = {"action": "create", "operation_id": "test-note", "kind": "decision",
                  "name": "Orchid", "value": "Blue"}
        record = self.ok("manage_record", create)["record"]
        self.assertEqual(record["scope"], "Cedar")
        self.denied("manage_record", {**create, "operation_id": "another", "scope": "Pine"})
        edit = {"action": "edit", "operation_id": "edit-note", "record_id": record["record_id"],
                "expected_version": record["version"], "value": "Yellow"}
        self.assertTrue(self.run_tool("manage_record", edit, PINE).is_error)
        self.assertEqual(self.ok("manage_record", edit)["record"]["value"], "Yellow")
        self.page("pine", "Cedar", entity_kind="project_definition", project_id=PINE)
        self.denied("manage_record", create)

    def test_capture_parent_is_not_caller_provenance_or_sent_to_classifier(self):
        from datetime import datetime, timedelta, timezone
        from second_brain_mcp.attributed_capture_recall import attributed_capture_context
        from second_brain_mcp.capture_taxonomy import process_capture_taxonomy
        from second_brain_mcp.triage_config import TriageConfig
        from tests.test_capture_taxonomy import Client, Store
        capture = self.ok("capture_memory", {"purpose": "record", "content": "Fresh apricots."})
        reports, _ = attributed_capture_context(self.root, "apricots")
        self.assertEqual([r["path"] for r in reports], [capture["path"]])
        self.assertNotIn("approved_project_id", reports[0]["provenance"])
        client = Client()
        vault = Vault(self.root, write_enabled=True, triage_config=TriageConfig(enabled=True, mode="automatic"))
        process_capture_taxonomy(vault, Store(), client, lambda: datetime.now(timezone.utc) + timedelta(seconds=1))
        self.assertNotIn("approved_project_id", client.calls[0][0]["provenance"])

    def test_direct_id_does_not_replace_legacy_scope_or_repair_empty_memberships(self):
        self.page("direct", "Pine", project_id=CEDAR)
        self.page("conflict", "Cedar", project_id=PINE)
        self.page("empty", "Cedar", [], project_id=CEDAR)
        for name in ("direct", "conflict", "empty"):
            with self.subTest(name=name):
                self.denied("retract_memory", {"path": f"wiki/{name}.md", "reason": "Test"})

    def test_locked_record_denial_does_not_initialize_private_storage(self):
        from second_brain_mcp import project_writes, task_store
        initial = project_writes._project(self.root, CEDAR)
        with patch.object(project_writes, "_project", side_effect=[initial, project_writes.ProjectWriteDenied()]):
            self.denied("manage_record", {"action": "create", "operation_id": "note", "kind": "decision",
                                           "name": "Orchid", "value": "Blue"})
        self.assertFalse((self.root / task_store.DB_REL).exists())

    def test_review_listing_filters_history_raw_and_ids_before_pagination(self):
        self.vault.append_review("Other", f"Plain text\n- Project ID: {CEDAR}")
        self.ok("ingest_source", {"title": "Pine source", "content": "Details."}, PINE)
        self.ok("ingest_source", {"title": "Cedar source", "content": "Details."})
        self.ok("capture_memory", {"purpose": "record", "content": "Review me.", "privacy": "sensitive"})
        page = self.ok("list_reviews", {"limit": 1, "include_raw": True})
        self.assertEqual(page["total"], 2)
        self.assertNotIn("Pine source", page["inbox"])
        self.assertNotIn("Other", page["inbox"])
        self.assertIn("Cedar source", page["inbox"])
        self.assertTrue(page["next_cursor"])
        self.assertTrue(self.run_tool("list_reviews", {"cursor": page["next_cursor"]}, PINE).is_error)
        rid = page["items"][0]["review_id"]
        self.assertEqual(self.ok("list_reviews", {"review_id": rid}, PINE)["total"], 0)
        self.assertEqual(self.ok("list_reviews", {}, None)["total"], 4)
        memory = self.vault.promote_review_to_memory(title="Cedar source", page_type="source", content="Approved.")
        self.assert_link(memory["memory_path"])
        self.assertEqual(self.meta(memory["memory_path"])["scope"], "Cedar")
        history = {"include_raw": True, "status": "resolved"}
        self.assertEqual(self.ok("list_reviews", history)["total"], 1)
        self.assertNotIn("Cedar source", json.dumps(self.ok("list_reviews", history, PINE)))

    def test_routed_concept_review_is_bound(self):
        from tests.test_vault_concepts_evals import FakeOpenAIClient
        self.executor = ToolExecutor(Vault(self.root, write_enabled=True, openai_enabled=True,
                                           openai_client=FakeOpenAIClient()))
        self.ok("draft_concepts_from_source", {"content": "Alpha concept.", "route": "review"})
        self.assertEqual(self.ok("list_reviews", {})["total"], 1)
        self.assertEqual(self.ok("list_reviews", {}, PINE)["total"], 0)

    def test_owner_promotes_bound_capture_without_losing_or_changing_parent(self):
        args = {"purpose": "request_review", "content": "Water regularly.", "scope": "Plant care"}
        self.ok("capture_memory", args)
        item, = self.ok("list_reviews", {})["items"]
        self.assertEqual(self.ok("list_reviews", {}, PINE)["total"], 0)
        inbox = self.root / "reviews/inbox.md"
        original = inbox.read_text()
        inbox.write_text(original.replace(CEDAR, PINE))
        with self.assertRaises(ValueError):
            self.vault.promote_review_to_memory(title=item["title"], content="Approved watering plan.")
        inbox.write_text(original)
        result = self.vault.promote_review_to_memory(title=item["title"], content="Approved watering plan.")
        self.assert_link(result["memory_path"])
        self.assertEqual(self.meta(result["memory_path"])["scope"], "Plant care")
        self.assertEqual(self.ok("capture_memory", args)["requested_action"]["status"], "resolved")

    def test_replayed_capture_checks_committed_project_line(self):
        args = {"purpose": "request_review", "content": "New report."}
        self.ok("capture_memory", args)
        inbox = self.root / "reviews/inbox.md"
        original = inbox.read_text()
        line = f"- Project ID: {CEDAR}\n"
        for altered in ("", line.replace(CEDAR, PINE), line * 2, line.replace(CEDAR, "unknown")):
            with self.subTest(line=altered):
                inbox.write_text(original.replace(line, altered))
                subprocess.run(["git", "commit", "-qm", "changed label", "--", "reviews/inbox.md"],
                               cwd=self.root, check=True, capture_output=True)
                retry = self.run_tool("capture_memory", args)
                self.assertTrue(retry.is_error)
                self.assertIn("capture_review_failed", retry.content[0]["text"])
                self.assertEqual(self.ok("list_reviews", {"include_raw": True}, PINE)["inbox"], "")

    def test_legacy_capture_can_recover_parent_from_verified_original_on_owner_promotion(self):
        args = {"purpose": "request_review", "content": "A prior capture.", "scope": "Fieldwork"}
        capture = self.ok("capture_memory", args)
        inbox = self.root / "reviews/inbox.md"
        inbox.write_text(inbox.read_text().replace(f"- Project ID: {CEDAR}\n", ""))
        item, = self.ok("list_reviews", {})["items"]
        self.assertEqual(self.ok("list_reviews", {}, PINE)["total"], 0)
        source = self.root / capture["path"]
        saved = source.read_bytes()
        source.write_bytes(saved + b"\n")
        self.assertEqual(self.ok("list_reviews", {})["total"], 0)
        with self.assertRaises(ValueError):
            self.vault.promote_review_to_memory(title=item["title"], content="Approved.")
        source.write_bytes(saved)
        result = self.vault.promote_review_to_memory(title=item["title"], content="Approved.")
        self.assert_link(result["memory_path"])
        self.assertEqual(self.ok("capture_memory", args)["requested_action"]["status"], "resolved")

    def test_tasks_require_project_scope_or_a_verified_project_page(self):
        create = {"basis": "user_request", "action": "create", "operation_id": "task1", "text": "Buy pots"}
        self.denied("manage_task", {**create, "scope": "Pine"})
        task = self.ok("manage_task", create)
        complete = {"basis": "user_request", "action": "complete", "operation_id": "finish1",
                    "task_id": task["task_id"], "expected_version": task["version"]}
        self.assertTrue(self.run_tool("manage_task", complete, PINE).is_error)
        self.assertEqual(self.ok("manage_task", complete)["status"], "done")
        ref = {"path": "wiki/foreign.md", "expected_content_sha256": hashlib.sha256(
            (self.root / "wiki/foreign.md").read_bytes()).hexdigest()}
        self.denied("manage_task", {**create, "operation_id": "task2", "read_page": ref})

    def test_legacy_ambiguity_and_missing_definitions_cannot_reassign_a_page(self):
        self.page("pine", "Red Cedar", entity_kind="project_definition", project_id=PINE)
        self.denied("retract_memory", {"path": "wiki/legacy.md", "reason": "Test"})
        self.page("pine", "Pine", entity_kind="project_definition", project_id=CEDAR)
        self.denied("retract_memory", {"path": "wiki/local.md", "reason": "Test"})

    def linked_task(self, scope):
        self.page("attached", scope, [PINE], speaker_role="owner", trust_zone="canonical", status="active")
        page = self.root / "wiki/attached.md"
        self.commit()
        ref = {"path": "wiki/attached.md", "expected_content_sha256": hashlib.sha256(page.read_bytes()).hexdigest()}
        task = self.ok("manage_task", {"basis": "user_request", "action": "create", "operation_id": "attach",
                       "read_page": ref, "text": "Water orchids"}, PINE)
        self.ok("manage_record", {"action": "create", "operation_id": "situation", "kind": "situation",
            "situation": "Garden", "name": "Orchids", "value": "Pending", "state": "open",
            "scope": scope, "tracks": {"kind": "task", "id": task["task_id"], "version": 1}}, None)
        return {"action": "complete", "operation_id": "water", "basis": "user_request",
                "task_id": task["task_id"], "expected_version": 1, "read_page": ref}

    def test_attached_task_cannot_update_a_situation_outside_the_grant(self):
        args = self.linked_task("Cedar")
        self.denied("manage_task", args, PINE)
        self.assertEqual(self.ok("list_commitments", {"scope": "Cedar"})["items"][0]["version"], 1)
        self.assertEqual(self.ok("list_records", {"kind": "situation"})["items"][0]["version"], 1)
        self.assertEqual(self.ok("manage_task", args, None)["situation_updates"][0]["version"], 2)

    def test_linked_situation_follows_verified_task_at_local_label(self):
        args = self.linked_task("Orchid QA")
        self.denied("manage_task", args, CEDAR)
        result = self.ok("manage_task", args, PINE)
        self.assertEqual(result["situation_updates"][0]["version"], 2)
        self.assertEqual(self.ok("manage_task", args, PINE)["situation_updates"], result["situation_updates"])
        self.denied("manage_record", {"action": "create", "operation_id": "direct", "kind": "decision",
                                      "scope": "Orchid QA", "name": "Flower", "value": "Purple"}, PINE)

    def test_linked_situation_cannot_use_global_as_a_local_label(self):
        self.denied("manage_task", self.linked_task("global"), PINE)

    def test_old_unscoped_transition_receipts_require_the_stored_project(self):
        create = {"action": "create", "operation_id": "before", "scope": "Cedar"}
        task = self.ok("manage_task", {**create, "basis": "user_request", "text": "Weigh seeds"}, None)
        record = self.ok("manage_record", {**create, "kind": "decision", "name": "Seeds", "value": "Blue"}, None)
        done = {"action": "complete", "operation_id": "weigh", "basis": "user_request",
                "task_id": task["task_id"], "expected_version": 1}
        edit = {"action": "edit", "operation_id": "color", "value": "Yellow",
                "record_id": record["record"]["record_id"], "expected_version": 1}
        for name, args in (("manage_task", done), ("manage_record", edit)):
            with self.subTest(name=name):
                original = self.ok(name, args, None)
                self.denied(name, args, PINE)
                receipt = self.ok(name, args)
                self.assertTrue(receipt["replayed"])
                self.assertEqual(receipt.get("record", receipt)["version"], 2)
                self.assertEqual(receipt.get("record"), original.get("record"))
                self.assertTrue(self.run_tool(name, {**args, "scope": "Cedar"}).is_error)

    def test_no_project_creation_cannot_be_replayed_as_a_scoped_create(self):
        create = {"action": "create", "operation_id": "prior"}
        for name, args in (("manage_task", {**create, "text": "Pick flowers", "basis": "user_request"}),
                           ("manage_record", {**create, "name": "Flowers", "kind": "decision", "value": "Blue"})):
            self.ok(name, args, None)
            self.assertTrue(self.run_tool(name, args).is_error)

    def test_linked_situation_cannot_use_ambiguous_primary_scope(self):
        args = self.linked_task("Pine")
        self.page("cedar", "Pine", entity_kind="project_definition", project_id=CEDAR)
        self.denied("manage_task", args, PINE)

    def test_unique_project_id_allows_a_new_wiki_note_even_when_two_projects_share_a_scope(self):
        self.page("pine", "Cedar", entity_kind="project_definition", project_id=PINE)
        args = {"title": "Lilies", "content": "Collect measurements."}
        saved = self.ok("save_memory", args)
        self.assert_link(saved["path"])
        self.assertNotIn(saved["path"], resolve_recall_project(self.root, PINE)[1])
        self.denied("manage_task", {"action": "create", "basis": "user_request",
                                    "operation_id": "task", "text": "Check the lilies."})

    def test_a_correction_cannot_target_a_foreign_page_with_the_same_local_label(self):
        path = "wiki/wrong.md"
        self.denied("manage_record", {"kind": "fact", "action": "create", "operation_id": "fact",
                    "name": "Orchid", "value": "New report", "replaces": "Old report",
                    "correction_source": {"path": path, "expected_content_sha256": hashlib.sha256(
                        (self.root / path).read_bytes()).hexdigest()}})

    def test_write_binding_clears_on_failure_and_respects_read_only_mode(self):
        from second_brain_mcp.project_writes import current
        args = {"title": "Rose", "content": "Fresh water."}
        self.assertTrue(ToolExecutor(Vault(self.root)).execute("save_memory", args, default_project=CEDAR).is_error)
        with patch.object(Vault, "save_memory", side_effect=ValueError("never echo")):
            self.assertTrue(self.run_tool("save_memory", args).is_error)
        self.assertIsNone(current())
        self.assertNotIn("project_memberships_json", self.meta(self.ok("save_memory", args, None)["path"]))
