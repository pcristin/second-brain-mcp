"""Owner agenda, situations, handoff and conditional workflows via real MCP handlers."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from tests import test_continuity as helpers
from tests.test_personal_records import RecordFixture


class PlanningFixture(RecordFixture):
    note = helpers.ContinuityTests.note
    task = helpers.ContinuityTests.task

    def agenda(self, **opts):
        return self.call("personal_agenda", today="2026-12-18", days_ahead=20, **opts)

    def event(self, name="Визит", **opts):
        return self.write("event", name, event_date="2026-12-21", **opts)


class AgendaTests(PlanningFixture):
    def test_reschedule_cancellation_and_separate_task_channels(self):
        event = self.event(event_time="10:15", timezone="Asia/Nicosia", preparation="Взять паспорт")
        self.assertEqual(self.agenda()["tentative"], [event])
        new = self.change(event, event_date="2026-12-27", event_status="confirmed")
        self.task("doc", "Взять документы", scope="global", due="2026-12-26")
        self.task("future", "Other", scope="global", due="2027-01-20")
        self.task("overdue", "Late", scope="global", due="2026-12-10")
        self.task("hidden", "Scope")
        self.event("Other", scope="Other")
        page = self.agenda(scope="global")
        self.assertEqual(page["confirmed"], [new])
        self.assertEqual(page["tentative"], [])
        self.assertEqual([t["text"] for t in page["tasks"]], ["Late", "Взять документы"])
        self.assertEqual(page["scheduling"], "not_performed")
        cancelled = self.change(new, event_status="cancelled")
        self.assertFalse(self.agenda()["confirmed"])
        self.assertEqual(self.read(record_id=event["record_id"], history=True), [cancelled, new, event])

    def test_date_window_and_pagination(self):
        self.write("event", "Поездка", event_date="2026-12-17", end_date="2026-12-18")
        self.write("event", "Past", event_date="2026-12-17")
        self.write("event", "Last", event_date="2027-01-07")
        self.write("event", "Future", event_date="2027-01-08")
        a = self.agenda(limit=1)
        self.assertTrue(a["partial"] and a["has_more"])
        b = self.agenda(limit=1, offset=a["next_offset"])
        self.assertEqual([x["name"] for x in a["tentative"] + b["tentative"]], ["Поездка", "Last"])

    def test_dated_leads_never_promote_or_leak(self):
        body = (
            "18 декабря сообщили, что договорились на прокат машины на 21 декабря 2026.\n"
            "Возможно, доставка 3 января.\n"
            "Payment due Jan 4, 2027.\n"
            "Бронь на 22.12.2026 отменена.\n"
            "Встреча 2026-12-23 перенесена на 2026-12-24.\n"
            "Flight 2027-01-08\n"
            "Build 2027-01-03\n"
            "> Встреча 25 декабря\n"
            "- [ ] Оплатить до 2026-12-27\n"
            "~~~\nMeeting on December 31, 2026\n~~~"
        )
        self.note("wiki/rental.md", "Home", "note", "Дела", body, updated="2026-12-28")
        for i, fields in enumerate(
            [
                {"privacy": "sensitive"},
                {"trust_zone": "protected"},
                {"speaker_role": "external"},
                {"status": "archived"},
                {"review_required": "true"},
                {"source_uri": "https://example.org"},
            ]
        ):
            self.note(f"wiki/x{i}.md", "Home", "note", "Private", "Встреча 27 декабря", **fields)
        self.note("wiki/out.md", "Other", "note", "Outside", "Встреча 28 декабря")
        page = self.agenda(scope="Home")
        self.assertFalse(page["confirmed"] or page["tentative"])
        leads = page["date_leads"]
        self.assertEqual(
            [it["date"] for it in leads], ["2026-12-21", "2026-12-24", "2027-01-03", "2027-01-04"]
        )
        self.assertEqual([it["inferred_year"] for it in leads], [False, False, True, False])
        for lead in leads:
            self.assertEqual(lead["read_page"]["path"], "wiki/rental.md")
            self.assertEqual(len(lead["read_page"]["expected_content_sha256"]), 64)
        self.assertFalse(page["tasks"])  # Ordinary note checkboxes are unconfirmed suggestions.
        self.assertFalse(self.read())

    def test_invalid_event_fields(self):
        self.reject(kind="event", name="Trip")
        for extra in (
            {"event_time": "24:01"},
            {"timezone": "Planet/Moon"},
            {"end_date": "2026-12-10"},
            {"event_time": "10:15"},
            {"event_status": "maybe"},
            {"value": "unrelated"},
        ):
            self.reject(kind="event", name="Trip", event_date="2026-12-21", **extra)


class SituationTests(PlanningFixture):
    def test_open_waiting_done_and_previous_since_with_scoped_leads(self):
        common = {"situation": "Переезд", "scope": "Home"}
        wait = self.write(
            "situation",
            "Вода",
            state="waiting",
            waiting_for="Муниципалитет",
            value="Заявка",
            date="2026-12-01",
            **common,
        )
        done = self.change(wait, state="done", value="Подключено", date="2026-12-15")
        self.assertNotIn("waiting_for", done)
        blocked = self.write(
            "situation",
            "Свет",
            state="blocked",
            value="Нужна справка",
            blocker="Нет счёта",
            date="2026-12-02",
            **common,
        )
        self.write("situation", "Газ", state="open", value="Уточнить", situation="Другой", scope="Home")
        appointment = self.event(**common)
        self.task(
            "call", "Уточнить дату у хозяина", scope="Home", list_name="Переезд", waiting_for="Сэм"
        )
        self.task("other", "Проверить", scope="Home")
        self.note("wiki/contract.md", "Home", "note", "Договор аренды", "Квитанция получена.")
        self.note("wiki/leak.md", "Work", "note", "Переезд", "Private")
        view = self.call("situation_overview", **common, aliases=["Договор аренды"], since="2026-12-12")
        self.assertEqual(view["done"], [done])
        self.assertEqual(view["outstanding"], [blocked])
        self.assertEqual(view["changes"][0]["previous"], wait)
        self.assertEqual(view["changes"][0]["current"], done)
        self.assertEqual(view["events"], [appointment])
        self.assertEqual([t["waiting_for"] for t in view["tasks"]], ["Сэм"])
        self.assertEqual([n["title"] for n in view["evidence"]], ["Договор аренды"])
        self.assertFalse(self.read(kind="reminder"))

    def test_state_and_identity_guards(self):
        self.reject(kind="situation", name="Вода", state="open", value="Заявка")
        self.reject(kind="situation", situation="Дом", name="Вода", state="waiting", value="Заявка")
        for case in ["Дом", "Офис"]:
            self.write("situation", "Вода", state="open", value="Заявка", situation=case)
        self.assertEqual(len(self.read(kind="situation", situation="Дом")), 1)
        self.assertFalse(self.call("situation_overview", situation="До")["outstanding"])

    def test_exact_pr_excludes_mentions_and_does_not_infer_deploy(self):
        for n, title in enumerate(
            [
                "PR 42 review REQUEST_CHANGES",
                "PR #42 third review APPROVE",
                "PR #420 merged",
                "PR #55 followed PR 42",
                "Build 42 deployed",
            ]
        ):
            self.note(
                f"wiki/n{n}.md",
                "Cedar",
                "note",
                title,
                "Mentions PR 42, not deployed",
                updated="2026-12-08",
            )
        self.task("a", "Deploy PR #420")
        self.task("b", "Follow up PR #42")
        cp = self.write(
            "checkpoint", "PR #42", stage="published", scope="Cedar", value="Opened", date="2026-12-01"
        )
        cp2 = self.change(cp, stage="changes_requested", value="Tests", blocker="Red", date="2026-12-05")
        cp3 = self.change(
            cp2, stage="approved", value="Reviewed", next_step="Await merge", date="2026-12-08"
        )
        self.assertNotIn("blocker", cp3)
        self.write("checkpoint", "PR #44", scope="Cedar", value="Mentions PR 42")
        for topic in ["42", "PR #42", "#42", "pr42"]:
            view = self.call(
                "project_catchup", project="Cedar", topic=topic, history=True, since="2026-12-06"
            )
            self.assertEqual(view["checkpoints"], [cp3])
            self.assertEqual(view["checkpoint_changes"], [{"previous": cp2, "current": cp3}])
            self.assertEqual(
                [n["title"] for n in view["evidence"]],
                ["PR #42 third review APPROVE", "PR 42 review REQUEST_CHANGES"],
            )
            self.assertEqual([t["text"] for t in view["open_tasks"]], ["Follow up PR #42"])
            self.assertIn("deployment", view["notice"])
        view = self.call(
            "project_catchup", project="Cedar", topic="42", since="2026-12-12", history=True
        )
        self.assertEqual(view["checkpoints"], [cp3])
        self.assertFalse(view["checkpoint_changes"])


class ConditionalTests(PlanningFixture):
    def test_event_completion_routes_only_its_own_cues(self):
        event = self.event()
        self.cue({"type": "after_event", "record_id": event["record_id"]})
        self.cue({"type": "shopping"})
        args = {
            "action": "edit",
            "record_id": event["record_id"],
            "expected_version": 1,
            "operation_id": "arrived",
            "event_status": "done",
        }
        receipt = self.call("manage_record", **args)
        view = self.call("check_conditions", **receipt["check_conditions"])
        self.assertEqual(len(view["ready"]), 1)
        self.assertFalse(view["waiting"])
        self.assertNotIn("check_conditions", self.call("manage_record", **args))
        self.change(receipt["record"], event_status="cancelled")
        self.assertFalse(self.call("check_conditions", **receipt["check_conditions"])["ready"])

    def cue(self, condition, **fields):
        return self.write("reminder", "Доставка", condition=condition, value="Проверить", **fields)

    def test_delivery_needs_exact_current_done_event(self):
        source = self.event()
        condition = {"type": "after_event", "record_id": source["record_id"]}
        self.reject(kind="reminder", name="A", scope="Other", value="B", condition=condition)
        cue = self.cue(condition)
        self.assertFalse(self.read(matching="Как там доставка?", scope="global"))
        self.assertFalse(self.call("check_conditions")["ready"])
        confirmed = self.change(source, event_status="confirmed")
        self.assertFalse(self.call("check_conditions")["ready"])
        done = self.change(confirmed, event_status="done")
        ready = self.call("check_conditions")["ready"]
        self.assertEqual(ready[0]["reminder"], cue)
        self.assertEqual(ready[0]["source_version"], done["version"])
        self.assertEqual(self.read(kind="reminder"), [cue])
        self.change(done, event_status="cancelled")
        self.assertFalse(self.call("check_conditions")["ready"])

    def test_explicit_observation_only_after_deadline(self):
        now = datetime.now(UTC)

        def deadline(minutes):
            return (now + timedelta(minutes=minutes)).isoformat()

        pending = {"type": "no_reply", "source": "Mail thread AC", "check_after": deadline(25)}
        soon = self.cue(pending)
        proof = {"outcome": "no_reply", "checked_at": deadline(-1), "evidence": "Thread AC checked"}
        self.reject("record_check", record_id=soon["record_id"], expected_version=1, observation=proof)
        self.assertFalse(self.call("check_conditions")["needs_check"])
        cue = self.cue({**pending, "check_after": deadline(-10)}, scope="Home")
        check = self.call("check_conditions", scope="Home")
        self.assertFalse(check["ready"])
        self.assertEqual(check["needs_check"][0]["reminder"], cue)
        self.assertFalse(self.read(matching="Доставка", scope="Home"))
        self.reject("edit", record_id=cue["record_id"], expected_version=1, observation=proof)
        for bad in [deadline(-11), deadline(1), "2026-10-09"]:
            self.reject(
                "record_check",
                record_id=cue["record_id"],
                expected_version=1,
                observation={**proof, "checked_at": bad},
            )
        verified = self.change(cue, "record_check", observation=proof)
        self.assertEqual(self.call("check_conditions")["ready"][0]["reminder"], verified)
        with patch("second_brain_mcp.conditions.now_utc", return_value=now + timedelta(hours=3)):
            self.assertFalse(self.call("check_conditions")["ready"])
        self.change(
            verified,
            "record_check",
            observation={**proof, "outcome": "replied", "checked_at": deadline(0)},
        )
        self.assertFalse(self.call("check_conditions")["ready"])

    def test_activity_requires_positive_current_intent_and_original_query(self):
        for name, activity, positive, negatives in [
            (
                "покупки",
                "shopping",
                "Иду за покупками, что взять?",
                ["Сколько потратил на покупки?", "Я не иду за покупками", "Пример: иду за покупками"],
            ),
            (
                "staging",
                "staging_release",
                "Готовим релиз на staging",
                [
                    "Как прошёл релиз на staging?",
                    "Не готовим релиз на staging",
                    "Готовим релиз на production",
                ],
            ),
        ]:
            cue = self.write("reminder", name, value="Проверить", condition={"type": activity})
            args = {"scope": "global", "compact": True}
            self.assertFalse(
                self.call("recall_context", query=positive, include_reminders=False, **args).get(
                    "personal_context"
                )
            )
            self.assertEqual(
                self.call("recall_context", query=positive, **args)["personal_context"]["items"], [cue]
            )
            for q in negatives:
                self.assertFalse(self.read(scope="global", matching=q), q)
            self.change(cue, "acknowledge")
            self.assertFalse(self.read(scope="global", matching=positive))
