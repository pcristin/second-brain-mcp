"""Cross-session catch-up, scope and periodic review of private state."""

import json
from datetime import UTC, datetime
from unittest import IsolatedAsyncioTestCase

from mcp import Client

from second_brain_mcp.mcp_adapter import create_sdk_server
from second_brain_mcp.vault import Vault
from tests.test_personal_records import RecordFixture


class ContinuityTests(RecordFixture):
    def test_pages_can_reach_every_open_item_without_overstating_coverage(self):
        for n in range(5):
            self.task(f"add-{n}", f"Prepare {n}")
        for tool, args, key in (
            ("project_catchup", {"project": "Cedar"}, "open_tasks"),
            ("periodic_review", {"scope": "Cedar", "today": "2026-10-10"}, "undated"),
        ):
            page = self.call(tool, **args, limit=3)
            self.assertTrue(page["has_more"] and page["partial"])
            tail = self.call(tool, **args, limit=3, offset=page["next_offset"])
            self.assertFalse(tail["has_more"])
            self.assertEqual(len({x["task_id"] for x in page[key] + tail[key]}), 5)

    def test_scoped_alias_keeps_global_definition_body_out(self):
        project_id = "45466d62-7db5-441a-bbbc-b00b84f8d1fa"
        path = "wiki/projects/hill.md"
        self.note(
            path,
            "",
            "project",
            "Hill Farm",
            "do not include",
            project_id=project_id,
            entity_kind="project_definition",
            aliases_json='["Farm"]',
        )
        record = self.write("decision", "Feed", scope="Hill Farm", value="Grain")
        for key in ("Farm", project_id, path):
            selected = self.call("project_catchup", project=key, scope="Hill Farm")
            self.assertEqual(selected["resolution"], "resolved")
            self.assertEqual(selected["decisions"], [record])
            self.assertNotIn("do not include", json.dumps(selected))

    def note(self, path, scope, kind, title, content, **extra):
        target = self.root / path
        target.parent.mkdir(exist_ok=True, parents=True)
        meta = {
            "title": title,
            "type": kind,
            "scope": scope,
            "speaker_role": "owner",
            "created": "2026-10-19",
            **extra,
        }
        target.write_text("---\n" + "".join(f"{k}: {v}\n" for k, v in meta.items()) + "---\n" + content)
        return target

    def task(self, op, text, scope="Cedar", **fields):
        return self.call(
            "manage_task",
            action="create",
            operation_id=op,
            basis="user_request",
            text=text,
            scope=scope,
            **fields,
        )

    def test_catchup_rebuilds_only_eligible_observations_and_checksums(self):
        self.note("wiki/projects/cedar.md", "Cedar", "project", "Cedar", "[[wiki/decisions/global.md]]")
        self.note(
            "wiki/decisions/global.md", "global", "decision", "Network", "Choose copper because of cost."
        )
        self.note("wiki/decisions/other.md", "Other", "decision", "Cedar", "do not include")
        self.note(
            "wiki/decisions/secret.md",
            "Cedar",
            "decision",
            "Excluded",
            "do not include",
            privacy="sensitive",
        )
        self.note(
            "wiki/decisions/new.md",
            "global",
            "decision",
            "Cedar feature",
            "Release passed",
            created="2026-10-31",
        )
        self.note("wiki/decisions/fake.md", "global", "decision", "Cedarwood feature", "do not include")
        self.note(
            "wiki/logs/s.md",
            "Cedar",
            "log",
            "Rollout",
            "Finished tests. Waiting on licence.",
            status="done",
        )
        self.task("launch", "Launch")
        self.task("noise", "do not include", scope="Other")
        self.write(
            "checkpoint",
            "Migration",
            scope="Cedar",
            value="Tests done",
            blocker="Await approval",
            next_step="Deploy",
        )
        self.write(
            "decision", "Cable", scope="Cedar", value="Copper", reason="Cost", alternatives=["Fiber"]
        )
        r = self.call("project_catchup", project="Cedar")
        self.assertNotIn("do not include", json.dumps(r))
        self.assertEqual(r["checkpoints"][0]["blocker"], "Await approval")
        self.assertEqual(r["decisions"][0]["reason"], "Cost")
        self.assertEqual(r["open_tasks"][0]["text"], "Launch")
        self.assertIn("Choose copper", json.dumps(r["evidence"]))
        self.assertIn("Finished tests", json.dumps(r["evidence"]))
        self.assertEqual(r["related"][0]["title"], "Cedar feature")
        for source in r["evidence"] + r["related"]:
            self.call("read_page", **source["read_page"])
        self.note(
            "wiki/logs/new.md", "Cedar", "log", "Launch update", "Release finished", created="2026-12-10"
        )
        scoped = self.call("project_catchup", project="Cedar", scope="Cedar", limit=1)
        self.assertEqual(scoped["evidence"][0]["title"], "Launch update")
        self.assertTrue(scoped["partial"])
        self.assertFalse(scoped["related"])
        self.assertNotIn("Choose copper", json.dumps(scoped))

    def test_decision_history_reports_superseded_without_promoting_it(self):
        self.note("wiki/old.md", "Cedar", "decision", "Cable v1", "Copper", superseded_by="wiki/new.md")
        self.note("wiki/new.md", "Cedar", "decision", "Cable v2", "Fiber", supersedes="wiki/old.md")
        ambiguous = self.call("project_catchup", project="Cedar", history=True)
        self.assertEqual(ambiguous["evidence"], [])
        self.assertTrue(ambiguous["partial"])
        self.note(
            "wiki/new.md",
            "Cedar",
            "decision",
            "Cable v2",
            "Fiber",
            supersedes="wiki/old.md",
            valid_from="2025-11-01",
        )
        self.note("wiki/unrelated.md", "Cedar", "decision", "School", "Unrelated")
        old = self.write("decision", "Cable", scope="Cedar", value="Copper", reason="Cheap")
        now = self.change(old, value="Fiber", reason="Distance")
        r = self.call("project_catchup", project="Cedar", topic="Cable", history=True)
        self.assertEqual(r["decisions"], [now])
        self.assertEqual(r["prior_decisions"], [old])
        self.assertEqual([v["title"] for v in r["evidence"]], ["Cable v2"])
        self.assertEqual([v["title"] for v in r["historical_evidence"]], ["Cable v1"])

    def test_review_preserves_original_due_after_edit_and_recurring_advance(self):
        self.note(
            "wiki/goals/plan.md",
            "Cedar",
            "goal",
            "Plan",
            "- [ ] Get books by 2026-01-31",
            trust_zone="protected",
        )
        (book,) = self.call("list_commitments")["items"]
        for item in (
            book,
            self.task("cycle", "Filter", due="2026-01-31", recurrence={"every": 1, "unit": "month"}),
        ):
            kw = {"read_page": item["read_page"]} if "read_page" in item else {}
            self.call(
                "manage_task",
                action="complete",
                basis="user_request",
                operation_id="ok-" + str(len(kw)),
                task_id=item["task_id"],
                expected_version=item["version"],
                **kw,
            )
        r = self.call("periodic_review", today=datetime.now(UTC).date().isoformat(), scope="Cedar")
        self.assertEqual([x["due"] for x in r["recently_completed"]], ["2026-01-31"] * 2)
        self.assertEqual(r["open_count"], 1)

    def test_weekly_review_buckets_only_real_open_tasks(self):
        self.note("wiki/ideas/test.md", "Cedar", "idea", "Notes", "- [ ] possibility")
        self.task("late", "Follow up", due="2026-12-10", waiting_for="Sam")
        self.task("future", "Future", due="2027-02-01")
        self.task("soon", "Buy food", due="2026-12-19")
        self.task("ignore", "other", scope="Other")
        self.task("later", "Schedule check")
        closed = self.task("done", "Completed", due="2026-11-04")
        self.call(
            "manage_task",
            action="complete",
            basis="user_request",
            operation_id="confirm",
            task_id=closed["task_id"],
            expected_version=closed["version"],
        )
        before = self.call("list_commitments", status="all")
        r = self.call("periodic_review", today="2026-12-18", scope="Cedar")
        self.assertEqual([t["text"] for t in r["overdue"]], ["Follow up"])
        self.assertEqual([t["text"] for t in r["upcoming"]], ["Buy food"])
        self.assertEqual([t["waiting_for"] for t in r["waiting"]], ["Sam"])
        self.assertEqual([t["text"] for t in r["undated"]], ["Schedule check"])
        self.assertNotIn("possibility", json.dumps(r))
        self.assertEqual(r["open_count"], 4)
        self.assertEqual(
            len(
                self.call("periodic_review", today=datetime.now(UTC).date().isoformat(), scope="Cedar")[
                    "recently_completed"
                ]
            ),
            1,
        )
        self.assertEqual(self.call("list_commitments", status="all"), before)
        self.assertEqual(r["scheduling"], "not_performed")


class ProtocolTests(IsolatedAsyncioTestCase):
    async def test_model_free_write_read_ack_with_separate_mcp_clients(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "wiki").mkdir()

            def server(write=False):
                return create_sdk_server(Vault(root, write_enabled=write, openai_enabled=False))

            async with Client(server(True), mode="legacy") as c:
                v = await c.call_tool(
                    "manage_record",
                    {
                        "action": "create",
                        "operation_id": "apply",
                        "kind": "reminder",
                        "name": "piano",
                        "value": "Check pedals",
                    },
                )
                self.assertFalse(v.is_error)
                a = v.structured_content["record"]
            async with Client(server(), mode="legacy") as c:
                self.assertNotIn("manage_record", [t.name for t in (await c.list_tools()).tools])
                answer = await c.call_tool("recall_context", {"query": "piano lesson"})
                self.assertEqual(answer.structured_content["personal_context"]["items"], [a])
            async with Client(server(True), mode="legacy") as c:
                changed = await c.call_tool(
                    "manage_record",
                    {
                        "action": "acknowledge",
                        "operation_id": "ok",
                        "record_id": a["record_id"],
                        "expected_version": a["version"],
                    },
                )
                self.assertFalse(changed.is_error)
                self.assertEqual(changed.structured_content["record"]["status"], "archived")
