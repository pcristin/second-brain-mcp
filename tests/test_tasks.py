"""Agent tasks must be reversible without a write to any source page."""

import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault


class TaskTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "vault"
        self.root.mkdir()
        self.db = self.root / ".second-brain-state/tasks.sqlite3"
        self.tool = ToolExecutor(Vault(self.root, write_enabled=True))

    def note(self, name="goals/prep", text="- [ ] Send the plan", **meta):
        path = self.root / f"wiki/{name}.md"
        path.parent.mkdir(exist_ok=True, parents=True)
        fields = {
            "type": "goal",
            "scope": "launch",
            "status": "active",
            "speaker_role": "owner",
            "trust_zone": "protected",
            "privacy": "personal",
            "title": "Prep",
        }
        fields.update(meta)
        page = "---\n" + "".join(f"{k}: {v}\n" for k, v in fields.items()) + "---\n" + text
        path.write_text(page)
        return {
            "path": path.relative_to(self.root).as_posix(),
            "expected_content_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }

    def listed(self, tool=None, **args):
        r = (tool or self.tool).execute("list_commitments", dict(today="2026-12-17", **args))
        self.assertFalse(r.is_error, r.content)
        return r.structured_content

    @staticmethod
    def args(action, op, item=None, **args):
        if item is not None:
            args.update(task_id=item["task_id"], expected_version=item["version"])
            if "read_page" in item:
                args.update(read_page=item["read_page"])
        return {"action": action, "basis": "user_request", "operation_id": op, **args}

    def apply(self, *a, **kw):
        r = self.tool.execute("manage_task", self.args(*a, **kw))
        self.assertFalse(r.is_error, r.content)
        result = r.structured_content
        self.assertEqual(result["scheduling"], "not_performed")
        self.assertEqual(result["delivery"], "unconfirmed")
        return result

    def rejected(self, *a, error="invalid tool arguments", **kw):
        r = self.tool.execute("manage_task", self.args(*a, **kw))
        self.assertTrue(r.is_error)
        self.assertIn(error, r.content[0]["text"])
        return r.content[0]["text"]

    def test_protected_cited_checkbox_round_trip_never_rewrites_or_copies_source(self):
        ref = self.note(sources='["https://example.org/plan"]')
        path = self.root / ref["path"]
        raw = path.read_bytes()
        generation = self.tool.vault.mutations.read_generation()
        (item,) = self.listed()["items"]
        self.assertEqual(item["origin"], "note")
        self.assertEqual(item["version"], 0)
        self.assertFalse(self.db.exists())
        receipt = self.apply("complete", "finish", item, basis="verified_completion")
        self.assertEqual((receipt["version"], receipt["status"]), (1, "done"))
        self.assertFalse(self.listed()["items"])
        (saved,) = self.listed(status="done", scope="launch")["items"]
        self.assertEqual(saved["read_page"], ref)
        self.assertEqual(saved["version"], 1)
        self.assertEqual(self.apply("reopen", "restore", saved)["status"], "open")
        replay = self.apply("complete", "finish", item, basis="verified_completion")
        self.assertTrue(replay["replayed"])
        (reopened,) = self.listed(task_id=item["task_id"])["items"]
        self.assertEqual(reopened["version"], 2)
        self.rejected("complete", "other", item, error="stale_task")
        self.rejected("cancel", "finish", reopened, error="operation_id")
        self.rejected("edit", "rename", reopened, text="Change source", error="wording")
        self.apply("edit", "due", reopened, due="2026-12-14")
        self.assertEqual(self.listed()["items"][0]["timing"], "overdue")
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(self.tool.vault.mutations.read_generation(), generation)
        self.assertNotIn(b"Send the plan", self.db.read_bytes())
        self.assertEqual(self.db.stat().st_mode & 0o777, 0o600)

    def test_standalone_lists_deadlines_cancel_pagination_and_read_only_gate(self):
        reader = ToolExecutor(Vault(self.root))
        self.assertNotIn("manage_task", reader.tool_registry)
        args = {"text": "Book train", "scope": "home", "list_name": "Trip", "due": "2026-12-17"}
        self.assertTrue(reader.execute("manage_task", self.args("create", "a", **args)).is_error)
        self.assertFalse(self.db.exists())
        added = self.apply("create", "a", **args)
        self.assertTrue(self.apply("create", "a", **args)["replayed"])
        self.apply("create", "b", text="Pack", list_name="Trip")
        page = self.listed(reader, list_name="Trip", limit=1)
        self.assertEqual(page["total"], 2)
        self.assertTrue(page["has_more"])
        self.assertEqual(self.listed(offset=1)["items"][0]["text"], "Pack")
        (item,) = self.listed(reader, scope="home")["items"]
        self.assertNotIn("read_page", item)
        self.assertEqual(item["task_id"], added["task_id"])
        self.assertEqual(item["timing"], "today")
        self.apply("edit", "c", item, text="Book bus", due="")
        (item,) = self.listed(scope="home", list_name="Trip")["items"]
        self.assertEqual((item["text"], item["timing"]), ("Book bus", "undated"))
        self.apply("cancel", "d", item)
        self.assertEqual(self.listed(scope="home")["total"], 0)
        (closed,) = self.listed(status="cancelled")["items"]
        self.rejected("complete", "e", closed, error="reopen")
        self.apply("reopen", "f", closed)
        self.assertEqual(self.listed(status="all")["total"], 2)

    def test_attachment_requires_live_eligible_owner_and_current_reference(self):
        ref = self.note("decisions/plan", "Launch Friday", type="decision", trust_zone="canonical")
        self.rejected("create", "bad-scope", read_page=ref, text="Test", scope="other")
        self.apply("create", "attach", read_page=ref, text="Test", list_name="QA")
        (task,) = self.listed(path=ref["path"])["items"]
        self.assertEqual((task["origin"], task["scope"], task["read_page"]), ("attached", "launch", ref))
        self.assertFalse(self.listed(scope="home")["items"])
        self.assertFalse(self.listed(path="wiki/other.md")["items"])
        self.rejected("complete", "no-hash", task_id=task["task_id"], expected_version=task["version"])
        updated = self.note("decisions/plan", "Launch Monday", type="decision", trust_zone="canonical")
        self.rejected("complete", "stale", task, error="stale_source")
        self.rejected("create", "stale2", read_page=ref, text="Test", error="stale_source")
        (current,) = self.listed()["items"]
        self.assertEqual(current["read_page"], updated)
        self.note(
            "decisions/plan", "Retracted", type="decision", trust_zone="canonical", status="archived"
        )
        self.assertFalse(self.listed(status="all")["items"])
        self.rejected("complete", "stale3", current)

    def test_repeated_note_scope_is_an_assertion_never_an_override(self):
        ref = self.note()
        self.rejected("create", "wrong", read_page=ref, text="Review", scope="Launch", error="scope")
        self.apply("create", "match", read_page=ref, text="Review", scope="launch")
        attached = next(t for t in self.listed()["items"] if t["origin"] == "attached")
        self.assertEqual((attached["read_page"], attached["scope"]), (ref, "launch"))
        self.rejected("edit", "move", attached, scope="other", text="Review again", error="scope")
        self.rejected("edit", "empty", attached, scope="launch", error="requires a change")
        self.apply("edit", "correct", attached, scope="launch", text="Review again")
        (goal,) = [item for item in self.listed()["items"] if item["origin"] == "note"]
        self.rejected("cancel", "move-goal", goal, scope="Launch", error="scope")
        self.rejected("complete", "extra", goal, scope="launch", due="2027-02-23", error="omit")
        self.apply("complete", "finish", goal, scope="launch")
        self.rejected("cancel", "old", goal, scope="launch", error="stale_task")
        (done,) = self.listed(status="done")["items"]
        self.assertEqual((done["scope"], done["read_page"], done["version"]), ("launch", ref, 1))
        self.assertEqual(
            hashlib.sha256((self.root / ref["path"]).read_bytes()).hexdigest(),
            ref["expected_content_sha256"],
        )
        self.note(text="The plan changed")
        self.rejected(
            "create", "stale", read_page=ref, scope="launch", text="Other", error="stale_source"
        )

    def test_standalone_scope_only_confirms_the_existing_target(self):
        self.apply("create", "add", scope="Orbit", text="Check DNS", list_name="Infra")
        (task,) = self.listed()["items"]
        self.rejected("complete", "list-confusion", task, scope="Infra", error="scope")
        self.rejected("edit", "move", task, scope="orbit", text="Check zone", error="scope")
        self.rejected("edit", "only-scope", task, scope="Orbit", error="requires a change")
        self.assertEqual(self.listed()["items"], [task])
        self.apply("complete", "ok", task, scope="Orbit")
        self.rejected("cancel", "stale", task, scope="Orbit", error="stale_task")
        (done,) = self.listed(status="done")["items"]
        self.assertEqual((done["scope"], done["list_name"], done["version"]), ("Orbit", "Infra", 2))
        self.rejected("reopen", "wrong", done, scope="global", error="scope")
        self.apply("reopen", "restore", done, scope="Orbit")
        self.assertEqual(self.listed(scope="Orbit")["total"], 1)

    def test_date_free_lookup_never_guesses_user_local_day(self):
        self.apply("create", "dated", text="Pay fee", due="2027-03-01")
        self.apply("create", "plain", text="File report")
        r = self.tool.execute("list_commitments", {"status": "all"})
        self.assertFalse(r.is_error, r.content)
        items = r.structured_content["items"]
        self.assertEqual(
            [(t["due"], t["timing"]) for t in items], [("2027-03-01", "dated"), ("", "undated")]
        )
        self.assertEqual(r.structured_content["today"], "")
        self.assertIn("local date", r.structured_content["notice"])
        self.assertEqual(self.listed()["items"][0]["timing"], "upcoming")
        self.assertTrue(self.tool.execute("list_commitments", {"today": ""}).is_error)
        self.assertTrue(self.tool.execute("list_commitments", {"today": "2027-02-30"}).is_error)

    def test_source_eligibility_and_ambiguous_tasks_cannot_be_overridden(self):
        for i, overrides in enumerate(
            [
                {"speaker_role": "assistant"},
                {"privacy": "sensitive"},
                {"trust_zone": "external"},
                {"type": "person"},
                {"review_required": "true"},
                {"valid_until": "2003-05-02"},
                {"source_uri": "https://example.org"},
                {"retracted_at": "2026-01-01"},
            ]
        ):
            ref = self.note(f"goals/noise-{i}", **overrides)
            self.rejected("create", f"unsafe-{i}", read_page=ref, text="Call")
        ref = self.note(text="- [ ] Call\n- [ ] Call")
        listed = self.listed(path=ref["path"])
        self.assertTrue(all("task_id" not in item for item in listed["items"]))
        self.rejected("complete", "fake", task_id="a" * 64, expected_version=0, read_page=ref)
        self.rejected("create", "path", text="New", read_page={**ref, "path": "../other.md"})

    def test_same_text_in_two_notes_cannot_be_crossed_or_silently_moved(self):
        a = self.note("goals/one", text="- [ ] Call")
        b = self.note("goals/two", text="- [ ] Call")
        (one,) = self.listed(path=a["path"])["items"]
        (two,) = self.listed(path=b["path"])["items"]
        self.assertNotEqual(one["task_id"], two["task_id"])
        self.rejected("complete", "swapped", {**one, "read_page": b})
        self.apply("complete", "first", one)
        self.assertEqual(self.listed()["items"], [two])
        self.apply("create", "attach", read_page=b, text="Check access")
        self.note("goals/two", text="- [ ] Call", scope="moved")
        (current,) = self.listed()["items"]
        self.assertNotEqual(two["task_id"], current["task_id"])
        self.assertEqual(current["scope"], "moved")

    def test_invalid_transition_cannot_write_under_other_action_or_claim_success(self):
        self.apply("create", "0", text="Return book")
        (item,) = self.listed()["items"]
        self.rejected("reopen", "1", item)
        self.rejected("complete", "2", item, text="Replace title")
        self.rejected("edit", "3", item, due="2027-02-29")
        self.rejected("edit", "4", item, scope="moved")
        self.rejected("edit", "5", item, text="Return book")
        self.rejected("create", "0", text="New task", error="operation_id")
        self.assertEqual(self.listed()["items"], [item])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM task_events").fetchone()[0], 1)

    def test_symlink_parent_and_journal_never_allow_external_writes_or_backups(self):
        from second_brain_mcp.task_store import TaskStoreUnavailable, snapshot

        dest = self.base / "external"
        dest.mkdir()
        self.db.parent.symlink_to(dest, target_is_directory=True)
        self.rejected("create", "try", text="Call", error="task_store_unavailable")
        with self.assertRaises(TaskStoreUnavailable):
            snapshot(self.root, self.base / "copy.db")
        self.assertEqual(list(dest.iterdir()), [])
        self.db.parent.unlink()
        self.db.parent.mkdir()
        self.db.with_suffix(".sqlite3-journal").symlink_to(dest / "file")
        self.rejected("create", "try", text="Call", error="task_store_unavailable")
        self.assertEqual(list(dest.iterdir()), [])

    def test_explicit_request_edit_and_reissue_after_source_changes(self):
        ref = self.note(text="Remind me to call Vera by 2026-12-20")
        (item,) = self.listed()["items"]
        self.apply("complete", "closed", item)
        self.note(text="Remind me to call Vera by 2026-12-20\n\nA different heading")
        self.assertFalse(self.listed()["items"])
        self.note(text="Remind me to call Maya by 2026-12-20")
        (current,) = self.listed()["items"]
        self.assertNotEqual(item["task_id"], current["task_id"])
        self.assertNotEqual(ref, current["read_page"])
        self.assertFalse(self.listed(status="done")["items"])

    def test_project_actions_respect_completion_reopening_and_historical_time(self):
        self.note("projects/launch", "# Launch", type="project", trust_zone="canonical")
        self.note(text="- [ ] Call the supplier\n- [ ] Test the lights")
        self.apply("create", "separate", text="Private extra", scope="launch")

        def actions(as_of=""):
            result = self.tool.vault.project_briefing("wiki/projects/launch.md", as_of=as_of)
            self.assertNotIn("Private extra", str(result))
            return [item["text"] for item in result["next_actions"]]

        first, other = actions()
        target = next(item for item in self.listed()["items"] if item["text"] == first)
        self.apply("complete", "finish", target)
        self.assertEqual(actions(), [other])
        self.assertEqual(actions("2001-01-01"), [first, other])
        (task,) = self.listed(status="done")["items"]
        self.apply("reopen", "oops", task)
        self.assertEqual(actions(), [first, other])
        self.assertEqual(actions(task["updated_at"]), [other])
        self.db.write_bytes(b"unreadable")
        self.assertFalse(actions())
        self.assertIn(
            "task_store_unavailable",
            self.tool.vault.project_briefing("wiki/projects/launch.md")["warnings"],
        )

    def test_new_goal_reference_checklist_appears_only_after_explicit_tracking(self):
        self.note("projects/launch", "# Launch", type="project", trust_zone="canonical")
        ref = self.note(text="- [ ] Send plan\n- [ ] Review data", task_tracking="explicit")

        def actions(as_of=""):
            return [
                item["text"]
                for item in self.tool.vault.project_briefing("wiki/projects/launch.md", as_of=as_of)[
                    "next_actions"
                ]
            ]

        self.assertEqual(self.listed()["items"], [])
        self.assertEqual(actions(), [])
        first, second = self.listed(status="suggested")["items"]
        self.rejected("complete", "premature", first, error="track")
        self.apply("track", "start", first)
        self.assertEqual(actions(), [first["text"]])
        self.assertEqual(actions("2000-01-01"), [])
        (active,) = self.listed()["items"]
        self.apply("complete", "finish", active)
        self.assertEqual(actions(), [])
        self.assertEqual(self.listed(status="suggested")["items"], [second])
        self.assertEqual(self.listed(status="done")["items"][0]["read_page"], ref)

    def test_bad_inputs_do_not_fall_back_to_internal_error_or_leak_content(self):
        for fields in [
            {"text": " "},
            {"text": "one\ntwo"},
            {"text": "token=DoNotStoreTHIS"},
            {"text": "Call", "list_name": "password=DoNotStoreTHIS"},
            {"text": "Call", "due": "2026-02-30"},
            {"text": "Call", "scope": " home"},
            {"text": "Call", "basis": "verified_completion"},
            {"task_id": "b" * 64},
        ]:
            self.assertNotIn("DoNotStoreTHIS", self.rejected("create", "invalid", **fields))
        self.rejected("complete", "no-id")
        self.rejected("create", "secret", text="Call", content="arbitrary replacement")
        self.assertFalse(self.db.exists())

    def test_simultaneous_writers_only_one_wins(self):
        self.note()
        (item,) = self.listed()["items"]

        def attempt(action):
            writer = ToolExecutor(Vault(self.root, write_enabled=True))
            return writer.execute("manage_task", self.args(action, action, item))

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, ["complete", "cancel"]))
        self.assertEqual(sum(not r.is_error for r in results), 1)
        self.assertIn("stale_task", next(r.content[0]["text"] for r in results if r.is_error))
        self.assertEqual(self.listed(status="all")["items"][0]["version"], 1)

    def test_unsafe_or_corrupt_store_fails_closed(self):
        self.note()
        self.db.parent.mkdir(exist_ok=True)
        outside = self.base / "outside"
        outside.write_text("untouched")
        self.db.symlink_to(outside)
        for _ in range(2):
            self.rejected("create", "x", text="Call", error="task_store_unavailable")
            listing = self.tool.execute("list_commitments", {"today": "2026-12-17"})
            self.assertTrue(listing.is_error)
            self.assertIn("task_store_unavailable", listing.content[0]["text"])
            self.db.unlink()
            self.db.write_text("damaged")
        self.assertEqual(outside.read_text(), "untouched")

    def test_both_backup_paths_restore_completed_and_standalone(self):
        from scripts.backup_second_brain import create_backup, restore_backup
        from second_brain_mcp.private_backup import (
            create_key,
            create_private_backup,
            restore_private_backup,
        )

        self.note()
        (item,) = self.listed()["items"]
        self.apply("complete", "finish", item)
        self.apply("create", "personal", text="Buy lamp", due="2027-02-01",
                   waiting_for="Sam",recurrence={"every":3,"unit":"month"})
        saved = self.tool.execute("manage_record",dict(action="create",operation_id="remember",
                                  kind="fact",name="Fixture",value="Maple"))
        self.assertFalse(saved.is_error)
        key = create_key(self.base / "key")
        output = self.base / "archives"
        archive = create_backup(self.root, output, service_unit=None)
        restore_backup(archive, self.base / "standard")
        private = create_private_backup(self.root, output, key)
        restore_private_backup(output / private["archive"], self.base / "private", key)
        for dirname in ("standard", "private"):
            reader = ToolExecutor(Vault(self.base / dirname))
            self.assertEqual([i["text"] for i in self.listed(reader)["items"]], ["Buy lamp"])
            restored = self.listed(reader)["items"][0]
            self.assertEqual(restored["recurrence"], {"every":3,"unit":"month"})
            self.assertEqual(restored["waiting_for"], "Sam")
            records = reader.execute("list_records",{})
            self.assertEqual(records.structured_content["items"],[saved.structured_content["record"]])
            self.assertEqual(self.listed(reader, status="done")["items"][0]["task_id"], item["task_id"])
