"""Adversarial cross-view cases for automatic and explicit changes."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from second_brain_mcp.personal_records import day
from tests.test_life_workflows import when
from tests.test_personal_planning import PlanningFixture


class LifecycleSafety(PlanningFixture):
    def test_consumption_never_treats_a_currency_amount_as_a_count(self):
        item = self.write("inventory", "Tea", inventory_type="consumable", unit="bag", quantity=1)
        result = self.tool.execute(
            "manage_record",
            dict(
                action="consume",
                operation_id="spend",
                amount=1,
                record_id=item["record_id"],
                expected_version=1,
            ),
        )
        self.assertTrue(result.is_error)
        self.assertIn("consume", result.content[0]["text"])
        self.assertIn("quantity", result.content[0]["text"])
        self.assertIn("omit amount", result.content[0]["text"])
        self.assertEqual(self.read(history=True), [item])

    def test_record_inventory_identifies_vault_write_capability_without_a_save(self):
        from second_brain_mcp.tool_executor import ToolExecutor
        from second_brain_mcp.vault import Vault

        for enabled in (False, True):
            executor = ToolExecutor(Vault(self.root, write_enabled=enabled))
            result = executor.execute("list_records", {"kind": "inventory", "scope": "global"})
            self.assertFalse(result.is_error)
            self.assertEqual("manage_record" in executor.tool_registry, enabled)
            self.assertEqual(result.structured_content["record_writes_enabled"], enabled)
            self.assertEqual(result.structured_content["items"], [])

    def test_blank_page_path_from_agent_is_an_argument_error(self):
        for path in ("", "   "):
            r = self.tool.execute("read_page", {"path": path})
            self.assertTrue(r.is_error)
            self.assertIn("invalid tool arguments: path", r.content[0]["text"])

    def test_event_name_finds_existing_record_for_undo_without_claiming_a_future_booking(self):
        for s in ("global", "Other"):
            event = self.event("Монтаж счётчика", scope=s)
            self.change(event, event_status="done")
        for q in ("Монтаж счётчика", "Верни событие «Монтаж счётчика» обратно"):
            hints = self.call("recall_context", query=q)["event_context"]
            self.assertEqual(len(hints["items"]), 1)
            self.assertEqual(hints["items"][0]["scope"], "global")
            self.assertEqual(hints["items"][0]["event_status"], "done")
        for q in ("Что с монтажом?", "Планы на 2030-02-20: Монтаж счётчика", "Счётчик"):
            self.assertNotIn("event_context", self.call("recall_context", query=q))

    def test_external_answer_selection_precedes_private_context_and_excludes_old_value(self):
        from second_brain_mcp import answer_routing

        self.note("wiki/old.md", "Home", "note", "Colour", "Colour was cyan.")
        self.note("wiki/foreign.md", "Other", "note", "Colour", "Colour was orange.")
        self.write("fact", "Colour", scope="Home", value="magenta", replaces="cyan")
        self.write("inventory", "Colour", scope="Home", inventory_type="asset", note="Internal detail")
        for mode in ("luna", "shadow"):
            with (
                patch.object(answer_routing, "provider", return_value=mode),
                patch.object(
                    answer_routing,
                    "prepare",
                    side_effect=answer_routing.luna.Withhold("source_too_large"),
                ) as prepare,
            ):
                result = self.call("answer_context", query="Colour", scope="Home")
            self.assertEqual(prepare.call_count, 1)
            evidence = prepare.call_args.args[2]
            for private in (
                "wiki/old.md",
                "wiki/foreign.md",
                "cyan",
                "magenta",
                "Internal detail",
                "inventory_context",
            ):
                self.assertNotIn(private, str(evidence))
            self.assertEqual(result["local_review"]["arguments"]["scope"], "Home")
            self.assertEqual(result["personal_context"]["items"][0]["value"], "magenta")
            self.assertIn("inventory_context", result)

    def test_empty_lists_identify_separate_sources_without_exposing_them(self):
        self.note("wiki/old.md", "global", "note", "Чай", "Чай — сенча")
        f = self.call("list_records", kind="fact", scope="global", name="Чай", history=True)
        self.assertFalse(f["items"])
        self.assertIn("replaces", f["notice"])
        self.assertIn("recall_context", f["notice"])
        self.assertNotIn("сенча", str(f))
        self.assertNotIn("replaces", self.call("list_records", matching="Чай", scope="global")["notice"])
        self.write("inventory", "Чай", inventory_type="consumable", unit="box", quantity=13)
        tasks = self.call("list_commitments", query="чай")
        self.assertFalse(tasks["items"])
        self.assertIn("inventory_status", tasks["notice"])
        self.assertNotIn("quantity", str(tasks))
        inv = self.call("inventory_status", today=day(), query="подписки")
        self.assertFalse(inv["items"])
        self.assertIn("omit query", inv["notice"])

    def test_generic_calendar_lookup_only_returns_events_for_explicit_date_and_scope(self):
        self.write("event", "Courier", event_date="2030-01-12")
        self.write("event", "Office", scope="Other", event_date="2030-01-12")
        self.write("event", "Flight", event_date="2030-01-12", event_status="cancelled")
        self.write(
            "event", "Stay", event_date="2030-01-10", end_date="2030-01-12", event_status="confirmed"
        )
        for method, query in [
            ("answer_context", "Plans on 2030-01-12"),
            ("recall_context", "Что в планах 2030-01-12?"),
        ]:
            view = self.call(method, query=query)
            self.assertEqual(
                sorted(i["name"] for i in view["event_context"]["items"]), ["Courier", "Stay"]
            )
            self.assertNotIn("Office", str(view))
            if method == "answer_context":
                self.assertTrue(view["missing_context"])
                self.assertIn("event_context", view["answer"])
        for query in ["Release 2030-01-12", "Планы на 2030-01-13", "Plans 2030-01-12 to 2030-01-14"]:
            self.assertNotIn("event_context", self.call("recall_context", query=query))

    def test_wiki_miss_is_distinct_from_private_evidence(self):
        self.write(
            "inventory",
            "Облако",
            inventory_type="subscription",
            renewal_date="2030-01-10",
            amount=15,
            currency="EUR",
        )
        lookup = self.call("answer_context", query="Какое следующее списание и сколько денег оставить?")
        self.assertIn("inventory_context", lookup["answer"])
        self.assertEqual(lookup["inventory_context"]["items"][0]["amount"], 15)
        self.assertEqual(lookup["citations"], [])
        self.assertNotIn("Облако", lookup["answer"])

    def test_direct_lookups_include_bounded_local_evidence_before_abstaining(self):
        for scope, env, label in [
            ("Cedar", "dev", "Dev"),
            ("Cedar", "prod", "Prod"),
            ("Other", "prod", "Foreign"),
        ]:
            self.write(
                "incident",
                label,
                scope=scope,
                environment=env,
                symptoms="E-112 timeout",
                failed_attempts=["Retry"],
                fix="Reset",
                verification="Printed",
            )
        self.write(
            "incident",
            "Maybe",
            scope="Cedar",
            environment="prod",
            symptoms="E-112 timeout",
            fix="Check cable",
        )
        self.write("inventory", "Лампа", inventory_type="asset", warranty_until=when(10))
        self.write("inventory", "Лампа2", inventory_type="asset", scope="Other", warranty_until=when(7))
        for tool in ("answer_context", "recall_context"):
            hints = self.call(tool, query="E-112 на prod, что помогло?", scope="Cedar")[
                "incident_context"
            ]
            self.assertEqual([r["name"] for r in hints["verified"]], ["Prod"])
            self.assertEqual([r["name"] for r in hints["unverified"]], ["Maybe"])
            self.assertNotIn("Foreign", str(hints))
            self.assertNotIn("incident_context", self.call(tool, query="E-112 на prod"))
            self.assertNotIn("incident_context", self.call(tool, query="E-1123 на prod", scope="Cedar"))
            view = self.call(tool, query="На что за месяц заканчивается гарантия?")["inventory_context"]
            self.assertEqual([i["name"] for i in view["items"]], ["Лампа"])
            self.assertNotIn("inventory_context", self.call(tool, query="План на выходные"))

    def test_stock_movement_effective_date_must_be_monotonic_and_real(self):
        stock = self.write(
            "inventory", "Кофе", inventory_type="consumable", date=when(-5), quantity=1, unit="пачка"
        )
        for delta in (-6, 1):
            self.reject(
                "purchase",
                record_id=stock["record_id"],
                expected_version=1,
                date=when(delta),
                quantity=2,
            )
        self.reject(
            "purchase",
            record_id=stock["record_id"],
            expected_version=1,
            date=when(-3),
            purchased_on=when(-2),
            quantity=2,
        )
        bought = self.change(
            stock,
            "purchase",
            date=when(-3),
            purchased_on=when(-3),
            quantity=2,
            amount=18,
            currency="EUR",
            merchant="Лавка",
        )
        self.assertEqual(bought["date"], when(-3))
        self.assertEqual(self.read(kind="inventory", as_of=when(-4)), [stock])
        used = self.change(bought, "consume", quantity=1, date=day())
        self.assertEqual(used["quantity"], 2)
        self.assertEqual(self.read(kind="inventory", as_of=when(-1)), [bought])
        self.assertEqual(len(self.call("inventory_status", today=day())["purchases"]), 1)

    def test_empty_lookup_separates_project_and_situation_without_widening(self):
        self.write("situation", "Power", situation="Move", value="Pending", state="open")
        view = self.call("list_records", kind="situation", scope="Move")
        self.assertFalse(view["items"])
        self.assertNotIn("Power", str(view))
        self.assertIn("situation=", view["notice"])
        self.assertIn("scope=global", view["notice"])
        self.assertNotIn(
            "situation=", self.call("list_records", matching="Move", scope="Move")["notice"]
        )
        self.assertEqual(
            self.call("list_records", kind="situation", situation="Move", scope="global")["total"], 1
        )

    def test_first_change_of_a_protected_checkbox_replays_link_and_preserves_note(self):
        path = "wiki/goals/plan.md"
        self.note(path, "Home", "goal", "Plan", "- [ ] Install meter", trust_zone="protected")
        content = (self.root / path).read_bytes()
        (task,) = self.call("list_commitments", scope="Home")["items"]
        self.assertEqual(task["version"], 0)
        self.write(
            "situation",
            "Electricity",
            situation="Move",
            scope="Home",
            state="blocked",
            value="Pending",
            blocker="Meter",
            tracks={"kind": "task", "id": task["task_id"], "version": 0},
        )
        args = {
            "action": "complete",
            "task_id": task["task_id"],
            "expected_version": 0,
            "read_page": task["read_page"],
            "basis": "user_request",
            "operation_id": "first",
        }
        saved = self.call("manage_task", **args)
        replay = self.call("manage_task", **args)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay.get("situation_updates"), saved["situation_updates"])
        self.assertEqual(self.read(kind="situation")[0]["state"], "done")
        self.assertEqual(len(self.read(kind="situation", history=True)), 2)
        self.assertEqual((self.root / path).read_bytes(), content)

    def test_task_retry_and_renamed_source(self):
        t = self.task("new", "Переезд", scope="Home")
        self.write(
            "situation",
            "Вода",
            situation="Квартира",
            scope="Home",
            state="blocked",
            value="Ждём",
            blocker="Счёт",
            tracks={"kind": "task", "id": t["task_id"], "version": 1},
        )
        args = {
            "action": "edit",
            "task_id": t["task_id"],
            "expected_version": 1,
            "basis": "user_request",
            "operation_id": "rename",
            "text": "Вода в офисе",
        }
        r = self.call("manage_task", **args)
        self.call(
            "manage_task",
            action="complete",
            task_id=t["task_id"],
            expected_version=2,
            basis="user_request",
            operation_id="done",
        )
        current = self.read(kind="situation")[0]
        self.assertNotIn("tracks", current)
        self.assertEqual(current["state"], "blocked")
        self.assertEqual(current["version"], 2)
        replay = self.call("manage_task", **args)
        self.assertTrue(replay["replayed"])
        self.assertEqual(r["situation_updates"], replay.get("situation_updates"))

    def test_parallel_spending_only_one_wins(self):
        row = self.write("inventory", "Чай", inventory_type="consumable", quantity=1, unit="пачка")

        def spend(i):
            return self.tool.execute(
                "manage_record",
                {
                    "action": "consume",
                    "quantity": 1,
                    "operation_id": f"spend-{i}",
                    "record_id": row["record_id"],
                    "expected_version": 1,
                },
            ).is_error

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(spend, range(4))), 3)
        self.assertEqual([r["quantity"] for r in self.read(history=True)], [0, 1])
        self.assertFalse(self.call("inventory_status", today=day())["purchases"])

    def test_no_future_count_or_fake_first_purchase(self):
        self.reject(kind="inventory", name="Coffee", inventory_type="asset", date=when(1))
        row = self.write("inventory", "Milk", inventory_type="consumable", unit="l", quantity=0)
        self.reject(
            "edit", record_id=row["record_id"], expected_version=1, quantity=5, purchased_on=day()
        )
        self.assertFalse(self.call("inventory_status", today=day())["purchases"])

    def test_undated_outstanding_and_unchecked_reply_are_not_overdue(self):
        self.task("none", "Ask for quote")
        self.task("wait", "Review", waiting_for="Jon")
        self.write(
            "reminder",
            "Invoice",
            value="Get a new quote",
            condition={
                "type": "no_reply",
                "source": "Invoice request",
                "check_after": "2025-10-02T08:00:00+03:00",
            },
        )
        page = self.call("daily_briefing", today=day())
        self.assertFalse(page["overdue"] or page["ready"])
        self.assertEqual(len(page["needs_check"]), 1)
        self.assertEqual([r["text"] for r in page["undated"]], ["Ask for quote"])
        self.assertEqual([r["text"] for r in page["waiting"]], ["Review"])

    def test_no_code_collision_or_generic_hit(self):
        self.write(
            "incident",
            "Print error",
            symptoms="Error ZX-18 timeout",
            fix="clear queue",
            verification="printed",
        )
        for q in ("Ошибка", "ZX-180", "ZX-18B", "ZX-18 and ZX-19", "error in backup"):
            self.assertFalse(self.call("troubleshoot", query=q)["verified"])
        self.assertFalse(self.call("troubleshoot", query="ZX-18", environment="prod")["verified"])

    def test_russian_correction_and_unchanged_history(self):
        name = "Доставка"
        self.note("wiki/place.md", "global", "note", name, "Доставка — Маяк.", created=when(-6))
        before = self.write("fact", name, value="Маяк", date=when(-5))
        now = self.change(before, value="Лес")
        for tool in ("recall_context", "answer_context"):
            result = self.call(tool, query="Что с доставкой?")
            self.assertNotIn("wiki/place.md", str(result))
            self.assertEqual(result["personal_context"]["items"][0]["value"], "Лес")
        result = self.call("recall_context", query=name, as_of=when(-1) + "T10:00:00Z")
        self.assertIn("wiki/place.md", str(result["recommended_context"]))
        self.change(now, "archive")
        self.assertTrue(self.call("recall_context", query=name)["recommended_context"])

    def test_reused_source_path_does_not_tombstone_unrelated_subject(self):
        path = "wiki/place.md"
        self.note(path, "Home", "note", "Квартира", "Подъезд — зелёный.")
        source = self.call("read_page", path=path)
        self.write(
            "fact",
            "Цвет подъезда",
            scope="Home",
            value="жёлтый",
            replaces="зелёный",
            correction_source={"path": path, "expected_content_sha256": source["content_sha256"]},
        )
        self.assertFalse(
            self.call("recall_context", query="Подъезд", scope="Home")["recommended_context"]
        )
        self.note(path, "Home", "note", "Зонт", "Зонт — зелёный.")
        self.assertTrue(self.call("recall_context", query="Зонт", scope="Home")["recommended_context"])

    def test_explicit_correction_cannot_target_secret_or_external_note(self):
        for i, options in enumerate([{"privacy": "sensitive"}, {"speaker_role": "external"}]):
            path = f"wiki/source{i}.md"
            self.note(path, "Home", "note", "Название", "Название — Парк.", **options)
            source = self.call("read_page", path=path)
            self.reject(
                kind="fact",
                name="Название",
                value="Музей",
                replaces="Парк",
                scope="Home",
                correction_source={"path": path, "expected_content_sha256": source["content_sha256"]},
            )
