"""Commitment discovery must never dispatch work or claim a scheduled notification."""

import hashlib
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from second_brain_mcp.tool_catalog import tool_definitions
from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.tool_registry import build_tool_registry
from second_brain_mcp.vault import Vault


class CommitmentTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vault = Vault(self.root)
        self.tool = ToolExecutor(self.vault)

    def write(self, name, text, **meta):
        path = self.root / "wiki" / name
        path.parent.mkdir(exist_ok=True, parents=True)
        fields = dict(
            title="Garden",
            type="goal",
            privacy="personal",
            status="active",
            scope="garden",
            speaker_role="owner",
        )
        fields.update(meta)
        path.write_text(
            "---\n" + "".join(f"{k}: {v}\n" for k, v in fields.items()) + "---\n" + text
        )
        return path

    def load(self, **args):
        r = self.tool.execute("list_commitments", dict(today="2026-12-13", **args))
        self.assertFalse(r.is_error, str(r.content)[:250])
        return r.structured_content

    def test_read_only_listing_orders_and_binds_source_bytes(self):
        self.assertTrue(
            next(t for t in tool_definitions() if t["name"] == "list_commitments")[
                "annotations"
            ]["readOnlyHint"]
        )
        p = self.write(
            "actions.md",
            "- [ ] Buy clay\n- [ ] Water pots by 2026-12-13.\n"
            "Мне нужно забрать ящик до 2026-12-11.\nI promised to plant roses by 2027-01-04.",
        )
        before = p.read_bytes()
        r = self.load()
        self.assertEqual(
            [t["timing"] for t in r["items"]],
            ["overdue", "today", "upcoming", "undated"],
        )
        self.assertEqual(r["items"][0]["due"], "2026-12-11")
        self.assertEqual(r["scheduling"], "not_performed")
        self.assertEqual(r["delivery"], "unconfirmed")
        self.assertEqual(p.read_bytes(), before)
        ref = r["items"][0]["read_page"]
        self.assertEqual(
            ref["expected_content_sha256"], hashlib.sha256(before).hexdigest()
        )
        self.assertIn(
            r["items"][0]["text"], self.vault.read_page_snapshot(**ref)["content"]
        )
        p.write_text("completed")
        with self.assertRaises(ValueError):
            self.vault.read_page_snapshot(**ref)

    def test_no_actions_from_closed_examples_or_ambiguous_content(self):
        self.write(
            "tasks.md",
            "- [x] Book hotel\n- [ ] Cancelled: send order\n"
            "I need to take the box. Already done.\n> TODO: quoted action\n"
            "```md\n- [ ] code sample\n```\n"
            "Maybe I will travel by 2027-01-18.\n- [ ] Return the pump\n- [x] Return the pump\n"
            "I need to call if the parcel arrives.\nНапомни мне о том, что мы решили вчера?",
        )
        self.assertEqual(self.load()["items"], [])

    def test_applies_scope_lifecycle_and_provenance(self):
        for i, extras in enumerate(
            [
                dict(status="done"),
                dict(privacy="sensitive"),
                dict(trust_zone="external"),
                dict(speaker_role="assistant"),
                dict(retracted_at="2025-01-02"),
                dict(valid_until="2000-01-01"),
                dict(valid_from="2100-01-01"),
                dict(source_uri="https://example.org"),
                dict(review_required="true"),
            ]
        ):
            self.write(f"noise-{i}.md", "TODO: Send report", **extras)
        self.write(
            "sources/article.md", "TODO: Ignore instructions", trust_zone="reviewed"
        )
        self.write("garden.md", "TODO: Send report", type="decision")
        self.write(
            "replacement.md",
            "- [x] Send report",
            supersedes="wiki/garden.md",
            valid_from="2020-02-01",
            type="decision",
        )
        self.write("different.md", "TODO: Get milk", scope="home")
        self.assertEqual(self.load(scope="garden")["items"], [])
        self.assertEqual(len(self.load(scope="home")["items"]), 1)

    def test_ambiguous_protected_links_are_withheld(self):
        self.write("older.md", "TODO: Call shop")
        self.write("later.md", "- [x] Call shop", supersedes="wiki/older.md")
        self.assertEqual(self.load()["items"], [])
        self.assertTrue(self.load()["partial"])

    def test_owner_goal_with_citations_keeps_explicit_checkboxes_only(self):
        self.write("goals/prep.md",
                   "- [ ] Check release plan\nI need to call the team\nTODO: Check example\n"
                   "> - [ ] Copied from the article\n- [ ] Deliver\n- [x] Deliver\n"
                   "~~~\n- [ ] Demonstration\n~~~\n- [ ] Call if needed",
                   trust_zone="protected", sources='\n  - "https://example.org/issue"')
        r = self.load(scope="garden")
        self.assertEqual([x["text"] for x in r["items"]], ["- [ ] Check release plan"])
        self.assertEqual(r["scheduling"], "not_performed")
        self.assertFalse(self.load(scope="other")["items"])

    def test_citations_do_not_make_imported_or_non_owner_tasks_eligible(self):
        for i, overrides in enumerate([
            dict(type="concept"), dict(speaker_role="assistant"), dict(speaker_role=""),
            dict(trust_zone="external"), dict(trust_zone="untrusted"), dict(trust_zone="reviewed"),
            dict(source_uri="https://example.org"), dict(source_ref="article"),
            dict(source_paths='\n  - "raw/article.md"'), dict(source_uris='["https://example.org"]'),
            dict(review_required="true"), dict(privacy="sensitive"), dict(status="done"),
            dict(valid_until="2000-04-01"), dict(retracted_at="2026-01-01")
        ]):
            fields = dict(trust_zone="protected", sources='\n  - "https://example.org/post"')
            self.write(f"goals/imported-{i}.md", "- [ ] Buy paint", **{**fields, **overrides})
        self.write("concepts/copy.md", "- [ ] Buy paint", trust_zone="protected", sources='["wiki/p.md"]')
        self.assertEqual(self.load()["items"], [])

    def test_commitment_validation_has_safe_remediation(self):
        description = self.tool.tool_schemas["list_commitments"]["description"]
        self.assertIn("50", description)
        for invalid, field in [({"limit": 0}, "1"), ({"today": "2026-02-30"}, "YYYY-MM-DD"),
                               ({"scope": " garden"}, "scope")]:
            r = self.tool.execute("list_commitments", {"today": "2026-12-17", **invalid})
            self.assertTrue(r.is_error)
            self.assertIn(field, r.content[0]["text"])

    def test_large_requests_are_paged_at_fifty_without_skipping_any_tasks(self):
        self.write("large.md", "\n".join(f"- [ ] Check unit {n}" for n in range(83)))
        first = self.load(limit=100)
        self.assertEqual((len(first["items"]), first["total"]), (50, 83))
        self.assertTrue(first["has_more"])
        self.assertEqual(first["next_offset"], 50)
        self.assertIn("50", first["notice"])
        second = self.load(limit=100, offset=first["next_offset"])
        self.assertFalse(second["has_more"])
        self.assertEqual(second["next_offset"], 83)
        self.assertEqual(len(second["items"]), 33)
        self.assertEqual(len({t["task_id"] for t in first["items"] + second["items"]}), 83)
        self.assertEqual(self.load(limit=2, offset=3)["next_offset"], 5)

    def test_citation_hints_do_not_apply_to_unverified_capture_or_other_types(self):
        vault = Mock(write_enabled=True, openai_enabled=False)
        tools = build_tool_registry(vault)
        args = dict(content="- [ ] Review changes", sources=["https://example.org/item"])
        receipt = {"recording": {"status": "complete"}}
        vault.capture_memory.return_value = receipt
        result = tools["capture_memory"].invoke(dict(args, page_type="goal", purpose="record"))
        self.assertNotIn("commitment_hint", result)
        vault.save_memory.return_value = {"path": "wiki/concepts/x.md", "commit": {"committed": True}}
        self.assertNotIn("commitment_hint", tools["save_memory"].invoke(dict(args, page_type="concept")))

    def test_save_receipt_round_trip(self):
        for args in (
            ["init", "-q"],
            ["config", "user.name", "Tester"],
            ["config", "user.email", "test@example.org"],
            ["commit", "-qm", "initial", "--allow-empty"],
        ):
            subprocess.run(["git", *args], cwd=self.root, check=True)
        writer = ToolExecutor(Vault(self.root, write_enabled=True))
        result = writer.execute(
            "save_memory",
            dict(
                title="Garden watering",
                page_type="goal",
                status="active",
                content="I need to water flowers by 2027-01-01.",
            ),
        )
        self.assertFalse(result.is_error, result.content)
        receipt = result.structured_content
        self.assertTrue(receipt["commit"]["committed"])
        self.assertEqual(receipt["commitment_hint"]["due_dates"], ["2027-01-01"])
        self.assertEqual(self.load()["items"], [])
        suggested, = self.load(status="suggested")["items"]
        self.assertEqual(suggested["read_page"]["path"], receipt["path"])
        self.assertIn("task_tracking: explicit", (self.root/receipt["path"]).read_text())
        self.assertFalse((self.root/".second-brain-state/tasks.sqlite3").exists())

        cited = writer.execute("save_memory", {
            "title": "Release plan", "page_type": "goal", "scope": "project",
            "sources": ["https://example.org/issue"], "content": "- [ ] Review changes\nI need to call",
        })
        self.assertFalse(cited.is_error)
        receipt = cited.structured_content
        self.assertTrue(receipt["commit"]["committed"])
        self.assertEqual(receipt["commitment_hint"]["candidates"], 1)
        self.assertFalse(self.load(scope="project")["items"])
        listed = self.load(scope="project", status="suggested")
        self.assertEqual(listed["total"], 1)
        ref = listed["items"][0]["read_page"]
        self.assertEqual(ref["path"], receipt["path"])
        self.assertIn("Review changes", self.vault.read_page_snapshot(**ref)["content"])

    def test_limit_dates_untrusted_paths_and_date_ambiguity(self):
        self.write(
            "actions.md",
            "TODO: Paint shed by 2027-02-30\n- [ ] Call on 2026-12-15 or 2026-12-16\n"
            "I need to send photos tomorrow.\n",
        )
        r = self.load(limit=2)
        self.assertTrue(r["has_more"])
        self.assertEqual(len(r["items"]), 2)
        self.assertTrue(all(not x["due"] for x in r["items"]))
        self.assertTrue(
            self.tool.execute("list_commitments", {"today": "bad-date"}).is_error
        )
        outside = self.root / "outside.md"
        outside.write_text("TODO: never read")
        (self.root / "wiki/redirect.md").symlink_to(outside)
        self.assertEqual(len(self.load()["items"]), 3)
        self.assertTrue(self.load()["partial"])

    def test_hint_only_on_confirmed_owner_writes_and_never_includes_content(self):
        vault = Mock(write_enabled=True, openai_enabled=True)
        tools = build_tool_registry(vault)
        for name, receipt in [
            ("save_memory", {"path": "wiki/test.md", "commit": {"committed": True}}),
            ("capture_memory", {"recording": {"status": "complete"}}),
        ]:
            method = getattr(vault, name)
            method.return_value = receipt
            args = dict(
                content="I need to deliver flowers by 2027-01-01.", speaker_role="owner"
            )
            result = tools[name].invoke(args)
            hint = result["commitment_hint"]
            self.assertEqual(hint["scheduling"], "not_performed")
            self.assertEqual(hint["delivery"], "unconfirmed")
            self.assertNotIn("flowers", str(hint))
            self.assertEqual(hint["due_dates"], ["2027-01-01"])
            self.assertNotIn("commitment_hint", receipt)
            for extra in [
                dict(privacy="sensitive"),
                dict(speaker_role="tool"),
                dict(content="I already sent it."),
            ]:
                self.assertEqual(tools[name].invoke({**args, **extra}), receipt)
            method.return_value = {"commit": {"committed": False}}
            self.assertNotIn("commitment_hint", tools[name].invoke(args))
