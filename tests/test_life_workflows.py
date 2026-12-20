"""Real MCP handlers against private, disposable stores. No model or scheduler required."""

from datetime import date, timedelta
from unittest.mock import patch

from second_brain_mcp.personal_records import day
from tests.test_personal_planning import PlanningFixture


def when(n):
    return (date.fromisoformat(day()) + timedelta(days=n)).isoformat()


class SituationMaintenance(PlanningFixture):
    def component(self, **kw):
        return self.write(
            "situation",
            "Электричество",
            situation="Переезд",
            scope="Home",
            value="Заявка",
            state="blocked",
            blocker="Ждём счёт",
            next_step="Позвонить",
            **kw,
        )

    def test_linked_event_undo_and_manual_override(self):
        event = self.event("Счёт", scope="Home", event_status="confirmed")
        link = {"kind": "event", "id": event["record_id"], "version": 1}
        record = self.component(tracks=link)
        self.assertEqual(self.read(kind="situation"), [record])
        other = self.event("Вода", scope="Home")
        self.change(other, event_status="done")
        self.assertEqual(self.read(kind="situation"), [record])
        args = {
            "action": "edit",
            "record_id": event["record_id"],
            "expected_version": 1,
            "operation_id": "finish",
            "event_status": "done",
        }
        receipt = self.call("manage_record", **args)
        result = self.call("situation_overview", situation="Переезд", scope="Home")
        done = result["done"][0]
        self.assertEqual(done["version"], 2)
        self.assertEqual(done["action"], "sync")
        self.assertEqual(done["tracks"]["version"], 2)
        self.assertNotIn("blocker", done)
        self.assertNotIn("next_step", done)
        self.assertEqual(receipt["situation_updates"][0]["record_id"], record["record_id"])
        replay = self.call("manage_record", **args)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["situation_updates"], receipt["situation_updates"])
        self.assertEqual(len(self.read(kind="situation", history=True)), 2)
        back = self.change(receipt["record"], event_status="confirmed")
        restored = self.read(kind="situation")[0]
        self.assertEqual(restored["blocker"], record["blocker"])
        self.assertEqual(restored["next_step"], record["next_step"])
        manual = self.change(restored, state="waiting", waiting_for="Игорь", value="Новый ответ")
        self.change(back, event_status="done")
        self.assertEqual(self.read(kind="situation"), [manual])

    def test_task_completion_and_reopen_update_in_same_transaction(self):
        t = self.task("new", "Получить справку", scope="Home")
        c = self.component(tracks={"kind": "task", "id": t["task_id"], "version": 1})
        args = {
            "action": "complete",
            "task_id": t["task_id"],
            "expected_version": 1,
            "basis": "user_request",
            "operation_id": "done",
        }
        with patch("second_brain_mcp.situation_links.sync", side_effect=ValueError("boom")):
            self.assertTrue(self.tool.execute("manage_task", args).is_error)
        self.assertEqual(self.call("list_commitments")["items"][0]["status"], "open")
        receipt = self.call("manage_task", **args)
        self.assertEqual(receipt["situation_updates"][0]["version"], 2)
        self.assertEqual(self.read(kind="situation")[0]["state"], "done")
        self.call(
            "manage_task",
            action="reopen",
            expected_version=2,
            operation_id="undo",
            task_id=t["task_id"],
            basis="user_request",
        )
        self.assertEqual(self.read(kind="situation")[0]["state"], c["state"])

    def test_only_explicit_current_scoped_nonrecurring_links(self):
        e = self.event(scope="Home")
        cyc = self.task(
            "cycle", "Filter", scope="Home", due=when(1), recurrence={"unit": "month", "every": 1}
        )
        for k, i, v, s in [
            ("event", e["record_id"], 1, "Other"),
            ("event", e["record_id"], 2, "Home"),
            ("task", cyc["task_id"], 1, "Home"),
            ("task", "0" * 64, 1, "Home"),
        ]:
            self.reject(
                kind="situation",
                name="Power",
                situation="Move",
                value="Wait",
                state="open",
                scope=s,
                tracks={"kind": k, "id": i, "version": v},
            )
        self.assertFalse(self.read(kind="situation"))

    def test_notes_propose_only_and_respect_scope_and_privacy(self):
        c = self.component()
        for n, fields in enumerate(
            [{}, {"speaker_role": "external"}, {"privacy": "sensitive"}, {"status": "archived"}]
        ):
            self.note(
                f"wiki/case{n}.md",
                "Home",
                "note",
                "Переезд",
                "Электричество подключили",
                created=day(),
                **fields,
            )
        self.note(
            "wiki/unrelated.md", "Home", "note", "Квартира", "Электричество подключили", created=day()
        )
        self.note("wiki/other.md", "Other", "note", "Переезд", "Электричество подключили", created=day())
        view = self.call("situation_overview", situation="Переезд")
        self.assertEqual(
            [x["source"]["read_page"]["path"] for x in view["updates_to_review"]], ["wiki/case0.md"]
        )
        self.assertEqual(view["updates_to_review"][0]["record_id"], c["record_id"])
        hit = self.call("recall_context", scope="Home", query="Подключили электричество")
        self.assertEqual(hit["situation_context"]["lookups"][0]["situation"], "Переезд")
        self.assertEqual(self.read(kind="situation", history=True), [c])


class Inventory(PlanningFixture):
    def stock(self):
        return self.write(
            "inventory", "Кофе", inventory_type="consumable", quantity=2, unit="кг", reorder_at=1
        )

    def test_purchase_consumption_retries_and_history(self):
        c = self.stock()
        c = self.change(c, "consume", quantity=1.5)
        self.assertEqual(c["quantity"], 0.5)
        v = self.call("inventory_status", today=day())
        self.assertEqual(v["low_stock"], [c])
        args = {
            "record_id": c["record_id"],
            "expected_version": c["version"],
            "operation_id": "paid",
            "action": "purchase",
            "quantity": 2,
            "amount": 36.90,
            "currency": "EUR",
            "merchant": "Roastery",
            "purchased_on": day(),
        }
        r = self.call("manage_record", **args)
        self.assertEqual(r["record"]["quantity"], 2.5)
        self.assertTrue(self.call("manage_record", **args)["replayed"])
        self.reject("consume", record_id=c["record_id"], expected_version=2, quantity=1)
        self.reject("consume", record_id=c["record_id"], expected_version=3, quantity=3)
        self.change(r["record"], reorder_at=2)
        v = self.call("inventory_status", today=day(), query="кофе")
        self.assertFalse(v["low_stock"])
        self.assertEqual(len(v["purchases"]), 1)
        purchase = v["purchases"][0]
        self.assertEqual(
            [purchase[k] for k in ("quantity", "amount", "currency", "merchant")],
            [2, 36.9, "EUR", "Roastery"],
        )
        self.assertFalse(self.call("list_commitments")["items"])

    def test_warranty_and_renewal_and_archive(self):
        item = self.write(
            "inventory",
            "Принтер",
            inventory_type="asset",
            purchased_on=when(-10),
            quantity=1,
            warranty_until=when(5),
            amount=80,
            currency="EUR",
        )
        sub = self.write(
            "inventory",
            "Music",
            inventory_type="subscription",
            renewal_date=when(3),
            amount=10,
            currency="EUR",
        )
        self.write("inventory", "Other", inventory_type="subscription", renewal_date=when(8))
        self.write(
            "inventory", "Private", scope="Work", inventory_type="subscription", renewal_date=day()
        )
        self.write("inventory", "Старый", inventory_type="asset", warranty_until=when(-1))
        v = self.call("inventory_status", today=day(), scope="global", days_ahead=7)
        self.assertEqual(v["renewals"], [sub])
        self.assertEqual(v["warranties"], [item])
        self.assertEqual(len(v["purchases"]), 1)
        self.change(sub, "archive")
        self.assertFalse(self.call("daily_briefing", today=day(), scope="global")["payments"])
        self.assertEqual(len(self.read(kind="inventory", name="Music", history=True)), 2)

    def test_invalid_units_amounts_and_future_purchases(self):
        for kw in [
            {"quantity": -1},
            {"amount": 3},
            {"currency": "EUR"},
            {"amount": -1, "currency": "EUR"},
            {"purchased_on": when(1)},
            {"warranty_until": when(-1), "purchased_on": day()},
        ]:
            self.reject(kind="inventory", name="Printer", inventory_type="asset", **kw)
        c = self.stock()
        for kw in [
            {"quantity": 0},
            {"quantity": 1, "unit": "л"},
            {"quantity": 1, "amount": 10},
            {"quantity": 1, "purchased_on": when(1)},
        ]:
            self.reject("purchase", record_id=c["record_id"], expected_version=1, **kw)
        self.assertEqual(self.read(), [c])


class Briefing(PlanningFixture):
    def test_scoped_daily_brief_no_side_effects(self):
        self.task("late", "Late", scope="global", due=when(-1))
        self.task("now", "Now", scope="global", due=day())
        self.task("later", "Later", scope="global", due=when(2))
        self.task("wait", "Reply", scope="global", waiting_for="Water")
        self.task("hidden", "Hidden", scope="Other", due=day())
        self.write("event", "Оптик", event_date=day(), event_status="confirmed", preparation="Паспорт")
        source = self.write("event", "Заказ", event_date=day())
        self.write("event", "Мастер", event_date=when(1))
        self.write("inventory", "Платёж", inventory_type="subscription", renewal_date=when(2))
        self.write("reminder", "покупки", value="Hidden", condition={"type": "shopping"})
        self.write("reminder", "спорт", value="Hidden")
        r = self.write(
            "reminder",
            "Заказ",
            value="Сверить",
            condition={"type": "after_event", "record_id": source["record_id"]},
        )
        self.change(source, event_status="done")
        before = self.read(history=True)
        b = self.call("daily_briefing", today=day(), scope="global")
        for section, name in [
            ("overdue", "Late"),
            ("due_today", "Now"),
            ("upcoming", "Later"),
            ("waiting", "Reply"),
        ]:
            self.assertEqual([row["text"] for row in b[section]], [name])
        self.assertEqual([x["name"] for x in b["payments"]], ["Платёж"])
        self.assertEqual([x["preparation"] for x in b["confirmed"]], ["Паспорт"])
        self.assertEqual([x["name"] for x in b["tentative"]], ["Мастер"])
        self.assertEqual([x["reminder"] for x in b["ready"]], [r])
        self.assertNotIn("Hidden", str(b))
        self.assertEqual(b["scheduling"], "not_performed")
        self.assertEqual(self.read(history=True), before)

    def test_inclusive_window_and_paging(self):
        for i in range(5):
            self.task(f"x{i}", f"X{i}", scope="Home", due=day())
        self.write("event", "Other", event_date=when(1))
        ids = set()
        for i in (0, 2, 4):
            b = self.call("daily_briefing", today=day(), limit=2, offset=i, days_ahead=0)
            ids.update(t["task_id"] for t in b["due_today"])
            self.assertEqual(b["has_more"], i < 4)
            self.assertFalse(b["tentative"])
        self.assertEqual(len(ids), 5)


class Incidents(PlanningFixture):
    def test_verified_only_environment_and_history(self):
        rec = self.write(
            "incident",
            "Печать",
            scope="Cedar",
            symptoms="Ошибка E-170",
            environment="dev",
            failed_attempts=["Restart"],
            root_cause="Queue",
            fix="Clear queue",
            verification="Test page printed",
        )
        self.write(
            "incident", "Другой", scope="Cedar", symptoms="Ошибка E-1700", environment="dev", fix="Wrong"
        )
        self.write("incident", "Печать", scope="Violet", symptoms="Ошибка E-170", fix="Wrong")
        self.write(
            "incident",
            "Другой сбой",
            scope="Cedar",
            symptoms="Ошибка E-170",
            environment="prod",
            fix="Wrong",
        )
        self.write(
            "incident",
            "Снова",
            scope="Cedar",
            symptoms="Ошибка E-170",
            environment="dev",
            fix="Try again",
        )
        q = {"scope": "Cedar", "query": "Снова ошибка E-170, что помогло?", "environment": "dev"}
        view = self.call("troubleshoot", **q)
        self.assertEqual(view["verified"], [rec])
        self.assertEqual([r["fix"] for r in view["unverified"]], ["Try again"])
        self.assertNotIn("Wrong", str(view))
        updated = self.change(rec, fix="Different fix")
        self.assertFalse(updated.get("verification"))
        self.assertFalse(self.call("troubleshoot", **q)["verified"])
        self.assertEqual(len(self.read(kind="incident", name="Печать", scope="Cedar", history=True)), 2)
        self.assertIn(
            "incident_context", self.call("recall_context", scope="Cedar", query="Ошибка E-170")
        )

    def test_notes_are_unverified_leads_with_citations(self):
        self.note("wiki/a.md", "Work", "note", "Сбой SMTP", "Раньше SMTP падал с ошибкой SMTP-150")
        self.note("wiki/x.md", "Work", "note", "SMTP-150", "Secret", privacy="sensitive")
        v = self.call("troubleshoot", scope="Work", query="Ошибка SMTP-150")
        self.assertEqual([i["read_page"]["path"] for i in v["evidence"]], ["wiki/a.md"])
        self.assertFalse(v["verified"])
        self.assertFalse(self.read())


class Corrections(PlanningFixture):
    def test_current_correction_filters_old_wiki_and_preserves_audit(self):
        path = "wiki/gate.md"
        self.note(path, "Home", "note", "Код подъезда", "Код подъезда — синий. Визит " + day())
        self.note("wiki/other.md", "Other", "note", "Код подъезда", "Код подъезда — синий.")
        self.note("wiki/car.md", "Home", "note", "Автомобиль", "Цвет машины синий.")
        ref = self.call("read_page", path=path)
        correction = self.write(
            "fact",
            "Код подъезда",
            scope="Home",
            value="зелёный",
            replaces="синий",
            correction_source={"path": path, "expected_content_sha256": ref["content_sha256"]},
        )
        for tool in ("answer_context", "recall_context"):
            result = self.call(tool, scope="Home", query="Какой код подъезда?")
            self.assertNotIn("синий", str(result).lower())
            self.assertNotIn(path, str(result.get("recommended_context", [])))
            self.assertEqual(result["personal_context"]["items"][0]["value"], "зелёный")
        self.assertIn("синий", self.call("read_page", path=path)["content"])
        self.assertEqual(self.read(kind="fact", history=True), [correction])
        self.assertTrue(
            self.call("recall_context", scope="Other", query="Код подъезда")["recommended_context"]
        )
        self.assertTrue(
            self.call("recall_context", scope="Home", query="Цвет машины")["recommended_context"]
        )
        self.assertFalse(self.call("personal_agenda", today=day(), scope="Home")["date_leads"])

    def test_multiple_corrections_undo_and_history(self):
        self.note("wiki/desk.md", "global", "note", "Desk", "Desk is oak")
        f = self.write("fact", "Desk", value="oak", date=when(-8))
        g = self.change(f, value="pine", date=when(-4))
        h = self.change(g, value="metal")
        answer = self.call("recall_context", query="Desk")
        self.assertNotIn("wiki/desk.md", str(answer["recommended_context"]))
        self.assertEqual(self.read(kind="fact", as_of=when(-6)), [f])
        self.assertEqual(self.read(kind="fact", history=True), [h, g, f])
        self.change(h, value="oak")
        self.assertTrue(self.call("recall_context", query="Desk")["recommended_context"])

    def test_wrong_scope_changed_or_unsupported_evidence_is_rejected(self):
        path = "wiki/place.md"
        self.note(path, "Home", "note", "Office", "Office is Oldtown.")
        sha = self.call("read_page", path=path)["content_sha256"]
        for scope, old, digest in [
            ("Home", "Other", sha),
            ("Work", "Oldtown", sha),
            ("Home", "Oldtown", "0" * 64),
        ]:
            self.reject(
                kind="fact",
                scope=scope,
                name="Office",
                value="Newtown",
                replaces=old,
                correction_source={"path": path, "expected_content_sha256": digest},
            )
        self.assertFalse(self.read())
