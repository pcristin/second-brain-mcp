"""Private record lifecycles through real handlers. No LLM, network or scheduler."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault


class RecordFixture(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "wiki").mkdir()
        self.tool = ToolExecutor(Vault(self.root, write_enabled=True))
        self.seq = 0

    def call(self, tool, **args):
        self.assertIn(tool, list(self.tool.tool_registry))
        result = self.tool.execute(tool, args)
        self.assertFalse(result.is_error, result.content)
        return result.structured_content

    def write(self, kind, name, **fields):
        self.seq += 1
        return self.call(
            "manage_record",
            action="create",
            kind=kind,
            name=name,
            operation_id=fields.pop("operation_id", f"add{self.seq}"),
            **fields,
        )["record"]

    def change(self, record, action="edit", **fields):
        self.seq += 1
        return self.call(
            "manage_record",
            action=action,
            operation_id=f"change{self.seq}",
            record_id=record["record_id"],
            expected_version=record["version"],
            **fields,
        )["record"]

    def reject(self, action="create", **fields):
        result = self.tool.execute("manage_record", dict(operation_id="invalid", action=action, **fields))
        self.assertTrue(result.is_error)
        self.assertIn("invalid tool arguments", result.content[0]["text"])
        self.assertNotIn("DoNotStore", result.content[0]["text"])

    def read(self, **filters):
        return self.call("list_records", **filters)["items"]


class PersonalTests(RecordFixture):
    def test_label_match_offers_only_current_scoped_collection_previews(self):
        self.write(
            "item",
            "Ember",
            collection="Restaurants",
            item_status="saved",
            rating=4,
            note="Private directions",
            link="https://example.org/path",
        )
        self.write("item", "Ember", collection="Restaurants", scope="Work", item_status="visited")
        self.write("item", "Future", collection="Restaurants", date="2099-01-01")
        removed = self.write("item", "Closed", collection="Restaurants")
        self.change(removed, "archive")

        def preview(q, **opts):
            return self.call("recall_context", query=q, compact=True, **opts).get("collection_context")

        global_result = preview("Which restaurant is saved?")
        self.assertIsNotNone(global_result)
        self.assertFalse(global_result["partial"])
        group = global_result["collections"][0]
        self.assertEqual(group["items"], [{"name": "Ember", "item_status": "saved", "rating": 4}])
        self.assertEqual(self.read(**group["list_records"])[0]["note"], "Private directions")
        self.assertEqual(
            preview("restaurants", scope="Work")["collections"][0]["items"],
            [{"name": "Ember", "item_status": "visited"}],
        )
        self.assertFalse(preview("restaurants", scope="Other"))
        self.assertFalse(preview("restaurants", as_of="2020-01-01"))
        self.assertFalse(preview("restaurants", page_types=["goal"]))
        self.assertFalse(preview("Restaurateurs"))
        self.assertFalse(preview("Ember"))
        for n in range(9):
            self.write("item", f"Place {n}", collection="Restaurants")
        many = preview("Restaurants")
        self.assertTrue(many["partial"])
        self.assertEqual(many["collections"][0]["total"], 10)
        self.assertEqual(len(many["collections"][0]["items"]), 8)

    def test_wiki_miss_routes_to_independent_inventory(self):
        r = self.call("recall_context", query="air filter", compact=True)
        self.assertIn("list_commitments", r.get("other_lookups", ""))
        self.assertIn("list_records", r["other_lookups"])
        self.assertNotIn(
            "other_lookups", self.call("recall_context", query="air filter", page_types=["goal"])
        )
        f = self.write("fact", "wheel", value="blue", operation_id="wheel:2026.12")
        self.assertEqual(self.read(record_id=f["record_id"]), [f])

    def test_high_priority_one_time_cue_survives_a_crowded_preview(self):
        cue = self.write("reminder", "tennis", value="Ask for a receipt")
        for i in range(6):
            self.write("fact", f"Sports {i}", value="Open", aliases=["tennis"])
        ctx = self.call("recall_context", query="tennis")["personal_context"]
        self.assertTrue(ctx["has_more"])
        self.assertEqual(ctx["items"][0], cue)

    def test_scheduled_rename_reserves_only_overlapping_intervals(self):
        now = self.write("fact", "vehicle", value="wagon")
        later = self.change(now, name="car", date="2090-01-10")
        self.change(later, name="suv", date="2090-01-20")
        self.reject(kind="fact", name="car", value="blue")
        self.assertEqual(self.read(as_of="2090-01-11", name="car"), [later])
        self.write("fact", "car", value="blue", date="2090-01-20")

    def test_effective_dates_apply_to_ordinary_recall_and_review(self):
        old = self.write("fact", "car", value="wagon")
        new = self.change(old, value="van", date="2090-02-01")
        self.assertEqual(self.read(name="car"), [old])
        self.assertEqual(self.read(name="car", today="2090-02-01"), [new])
        self.assertEqual(self.read(name="car", history=True), [new, old])
        self.assertEqual(self.call("recall_context", query="my car")["personal_context"]["items"], [old])
        self.write("decision", "Cable", value="Copper", date="2090-01-20", scope="Cedar")
        self.assertFalse(self.call("project_catchup", project="Cedar")["decisions"])
        self.reject(kind="reminder", name="boat", value="Ask", date="2090-01-02", expires="2090-01-01")
        r = self.write("reminder", "boat", value="Ask", date="2090-01-02", expires="2090-01-05")
        self.assertFalse(self.read(matching="boat", today="2090-01-01"))
        self.assertEqual(self.read(matching="boat", today="2090-01-02"), [r])
        self.assertFalse(self.read(matching="boat", today="2090-01-05"))
        self.assertNotIn("personal_context", self.call("recall_context", query="boat"))

    def test_collection_update_filter_archive_restore_and_independence(self):
        a = self.write(
            "item",
            "Lido",
            collection="Food",
            link="https://example.org",
            note="Patio",
            rating=4,
            tags=["pizza"],
            attributes=[{"key": "city", "value": "Rome"}],
        )
        b = self.write("item", "Lido", collection="Travel")
        self.reject(kind="item", name="lido", collection="food")
        edited = self.change(a, item_status="visited")
        self.assertEqual(
            self.read(query="patio", collection="food", tag="Pizza", item_status="visited", min_rating=4),
            [edited],
        )
        self.assertEqual(edited["attributes"], a["attributes"])
        self.assertEqual(edited["link"], a["link"])
        old = self.change(edited, "archive")
        self.assertEqual(self.read(), [b])
        self.change(old, "restore")
        self.assertEqual(self.call("list_records", limit=1)["total"], 2)
        self.assertEqual(self.call("list_commitments", status="all")["total"], 0)
        self.assertFalse(list((self.root / "wiki").iterdir()))

    def test_fact_history_replay_scope_restart_and_read_only(self):
        create = {
            "operation_id": "first",
            "kind": "fact",
            "name": "car",
            "value": "wagon",
            "date": "2026-12-01",
        }
        a = self.call("manage_record", action="create", **create)["record"]
        b = self.change(a, value="van", date="2026-12-08")
        self.reject("edit", record_id=a["record_id"], expected_version=a["version"], value="bicycle")
        self.assertTrue(self.call("manage_record", action="create", **create)["replayed"])
        self.write("fact", "car", scope="Work", value="truck")
        self.tool = ToolExecutor(Vault(self.root))
        self.assertNotIn("manage_record", self.tool.tool_registry)
        self.assertEqual(self.read(name="Car", scope="global"), [b])
        self.assertEqual(self.read(record_id=a["record_id"], history=True), [b, a])
        self.assertEqual(self.read(as_of="2026-12-05", scope="global"), [a])
        self.assertEqual(
            self.call("recall_context", query="What is my car?", compact=True)["personal_context"][
                "items"
            ],
            [b],
        )
        self.assertNotIn("personal_context", self.call("recall_context", query="my car", scope="Other"))
        self.assertNotIn(
            "personal_context", self.call("recall_context", query="car", page_types=["goal"])
        )

    def test_measurements_are_separate_by_unit_and_summary_covers_all_pages(self):
        for day, n in [(2, 6), (1, 4), (4, 5)]:
            self.write("measurement", "run", number=n, unit="km", date=f"2026-11-0{day}")
        self.write("measurement", "run", number=2, unit="mi", date="2026-11-05")
        self.write("measurement", "run", number=1, unit="km", date="2026-10-15")
        self.write("measurement", "run", number=80, unit="km", date="2026-11-07", scope="Club")
        r = self.call(
            "list_records",
            kind="measurement",
            name="Run",
            since="2026-11-01",
            as_of="2026-11-06",
            scope="global",
            limit=1,
        )
        self.assertEqual((r["total"], r["has_more"], r["next_offset"]), (4, True, 1))
        self.assertEqual(len(r["trends"]), 2)
        km = next(s for s in r["trends"] if s["unit"] == "km")
        self.assertEqual(
            [km[k] for k in ("count", "min", "max", "first", "last", "average", "change", "sum")],
            [3, 4, 6, 4, 5, 5, 1, 15],
        )
        self.assertFalse(self.call("list_records", kind="measurement", history=True)["trends"])

    def test_cues_require_topic_and_do_not_consume_on_read(self):
        a = self.write(
            "reminder", "sailing lessons", value="Check wind", aliases=["уроки парусного спорта"]
        )

        def find(q, **kw):
            return (
                self.call("recall_context", query=q, compact=True, **kw)
                .get("personal_context", {})
                .get("items", [])
            )

        self.assertEqual(find("Should I book sailing lessons?"), [a])
        self.assertEqual(find("уроки парусного спорта"), [a])
        self.assertFalse(find("Piano lessons"))
        self.assertFalse(find("sailing lessons", scope="Other"))
        self.assertFalse(find("sailing lessons", as_of="2000-01-01"))
        snoozed = self.change(a, "snooze", snooze_until="2099-12-01")
        self.assertFalse(find("sailing lessons"))
        self.assertFalse(self.read(kind="reminder"))
        self.assertEqual(self.read(kind="reminder", status="all"), [snoozed])
        self.assertEqual(self.read(record_id=a["record_id"]), [snoozed])
        self.assertEqual(
            self.read(kind="reminder", matching="sailing lessons", today="2099-12-02"), [snoozed]
        )
        self.change(snoozed, "acknowledge")
        self.assertFalse(self.read(kind="reminder"))
        self.assertFalse(find("sailing lessons"))

    def test_one_time_cue_offers_version_bound_ack_for_writable_clients(self):
        a = self.write("reminder", "piano", value="Take music")
        self.reject(
            "edit",
            record_id=a["record_id"],
            expected_version=a["version"],
            value="Check time",
            date="2099-03-01",
        )
        self.write("reminder", "piano", value="Check schedule", repeat=True)
        preview = self.call("recall_context", query="piano")["personal_context"]
        self.assertEqual(len(preview["items"]), 2)
        (ack,) = preview["acknowledge_after_showing"]
        self.assertEqual(ack["record_id"], a["record_id"])
        r = self.call("manage_record", **ack)
        self.assertEqual(self.read(**r["verify_with_list_records"]), [r["record"]])
        self.assertTrue(self.call("manage_record", **ack)["replayed"])
        self.assertEqual(
            self.call("recall_context", query="piano")["personal_context"]["acknowledge_after_showing"],
            [],
        )

    def test_recall_skips_unrelated_tracker_and_collection_payloads(self):
        from unittest.mock import patch

        from second_brain_mcp import personal_records

        self.write("measurement", "Run", number=4, unit="m", date="2025-01-01")
        self.reject(kind="measurement", name="run", number=4.0, unit="m", date="2025-01-01")
        self.write("item", "Run", collection="Films")
        self.write("fact", "Run", value="Morning")
        with patch.object(personal_records, "decode", wraps=personal_records.decode) as decode:
            self.assertEqual(len(self.read(matching="run")), 1)
            self.assertEqual(decode.call_count, 1)

    def test_suppressed_and_expired_reminders(self):
        a = self.write("reminder", "housing", value="garden", repeat=True, expires="2090-05-01")
        self.change(a, "acknowledge")
        self.assertTrue(self.read(matching="housing", today="2090-04-30"))
        self.assertFalse(self.read(matching="housing", today="2090-05-01"))
        self.assertFalse(self.read(kind="reminder", today="2090-05-01"))
        self.assertTrue(self.read(kind="reminder", today="2090-05-01", history=True))
        self.assertTrue(self.read(kind="reminder", status="all"))

    def test_decision_change_does_not_copy_old_rationale(self):
        a = self.write(
            "decision", "Cable", scope="Cedar", value="Copper", reason="Cost", alternatives=["Fiber"]
        )
        b = self.change(a, value="Fiber", reason="Distance")
        self.assertFalse(b.get("alternatives"))
        self.assertEqual(self.read(kind="decision", scope="Cedar", history=True), [b, a])
        self.assertFalse(self.read(kind="decision", scope="Other"))

    def test_reject_invalid_data_without_writing_or_echoing_it(self):
        for bad in [
            {"kind": "fact", "name": "Car", "value": "password=DoNotStoreTHIS"},
            {"kind": "item", "collection": "List", "name": "Hello", "link": "https://a:bad/page"},
            {
                "kind": "item",
                "collection": "List",
                "name": "Hello",
                "link": "https://a/?signature=DoNotStore",
            },
            {"kind": "decision", "name": "Hello", "value": "Yes", "link": "https://a b/"},
            {"kind": "fact", "name": "Hello", "value": "Yes", "note": "See https://u:DoNotStore@host/"},
            {"kind": "item", "collection": "List", "name": "Hello", "link": "javascript:alert(1)"},
            {
                "kind": "measurement",
                "name": "walk",
                "number": float("inf"),
                "date": "2026-01-01",
                "unit": "m",
            },
            {"kind": "measurement", "name": "cost", "date": "2027-02-29", "unit": "USD", "number": 3},
            {"kind": "fact", "name": "X", "value": "A", "rating": 2},
            {"kind": "decision", "name": "Choose", "value": "a", "reason": "   "},
            {"kind": "reminder", "name": "x", "value": "alert", "scope": " "},
        ]:
            self.reject(**bad)
        self.assertFalse(self.read(status="all", history=True))

    def test_simultaneous_edit_only_one_wins(self):
        item = self.write("fact", "vehicle", value="bike")

        def update(value):
            return ToolExecutor(Vault(self.root, write_enabled=True)).execute(
                "manage_record",
                {
                    "action": "edit",
                    "record_id": item["record_id"],
                    "expected_version": 1,
                    "value": value,
                    "operation_id": value,
                },
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(update, ["blue", "red"]))
        self.assertEqual(sum(not r.is_error for r in results), 1)
        self.assertEqual(len(self.read(history=True)), 2)
