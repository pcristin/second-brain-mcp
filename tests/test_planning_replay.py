"""Bilingual replay of evidence selection, activity triggers, history and read-only behavior."""

from datetime import UTC, datetime, timedelta

from tests.test_personal_planning import PlanningFixture

SHOP = (
    "Иду за покупками. Что мне не забыть?",
    "Собираюсь в магазин, что не забыть из списка?",
    "Я уже в магазине. Напомни, что взять?",
    "Иду в магазин, что взять?",
    "Идём за продуктами",
    "Мы уже в супермаркете",
    "Еду за покупками",
    "Что купить в магазине?",
    "Я в магазине, где список?",
    "Собираюсь за продуктами",
    "Едем в супермаркет",
    "Я сейчас в магазине",
    "I'm going shopping",
    "I'm at the supermarket",
    "We're in the store",
    "Пошли за покупками",
    "Что нам докупить в магазине?",
    "Иду за покупками",
    "Heading to the store",
)
RELEASE = (
    "В проекте Cedar начинаем готовить релиз на staging. Что важно не забыть?",
    "Готовим релиз на staging, что нам не забыть?",
    "Готовлю релиз на стейдж",
    "Подготовь релиз на staging",
    "Начинаем релиз на staging",
    "Собираем новый staging-релиз",
    "Готовим следующий релиз на стейджинг",
    "Начинаем подготовку релиза на staging",
    "Начинаю готовить релиз на staging",
    "Готовим Cedar релиз на staging",
    "Подготовь staging release",
    "Start the staging release",
    "Prepare a release for staging",
    "Cut the staging release",
    "I'm preparing the next staging release",
    "Preparing Cedar release to staging",
    "Готовим staging-релиз",
    "Запускаем релиз на staging",
)
NO_ACTIVITY = (
    "Что мне не забыть, если завтра иду за покупками?",
    "Сейчас не иду в магазин. Что не забыть завтра?",
    "Готовим релиз на staging, не напоминай мне ничего!",
    "Напомни, когда я в магазине",
    "Обсудим покупки?",
    "А где чек за покупки?",
    "Вчера ходил за покупками",
    "Я не иду в магазин",
    "Я завтра иду за продуктами",
    "Пример: я в магазине",
    "Переведи «я в магазине»",
    "Вспомни, как я в магазине искал товар",
    "Не напоминай ничего, иду в магазин",
    "Если я в магазине, что бы ты сделал?",
    "Покажи напоминания о покупках",
    "В магазин идти не буду",
    "She is going shopping",
    "I'm not going shopping",
    "I was at the store yesterday",
    "What if I'm going shopping?",
    "Что по последнему релизу на staging?",
    "А когда готовим релиз на staging?",
    "Напомни, как мы готовили релиз на staging",
    "Отменяем релиз на staging",
    "Не готовим релиз на staging",
    "Вчера был релиз на staging",
    "Готовим релиз на production",
    "Обсудим разницу между staging и production",
    "Покажи пример: готовлю релиз на staging",
    "Цитата: готовим релиз на staging",
    "Проверь историю релизов",
    "Cancel the staging release",
    "We're not preparing the staging release",
    "Did we prepare a release for staging?",
    "Documentation: prepare a release for staging",
    "Проверим, почему мы готовим релиз на staging?",
)
DATES = (
    ("Встреча 21 декабря 2026 года", ["2026-12-21"]),
    ("Приём у врача 20.12.2026", ["2026-12-20"]),
    ("Оплата аренды до 2026-12-31", ["2026-12-31"]),
    ("Списание ожидается 9 января", ["2027-01-09"]),
    ("Курьер приедет 3 января", ["2027-01-03"]),
    ("Подтвердили вылет 9 или 10 января", ["2027-01-09", "2027-01-10"]),
    ("Прилёт 25/26 декабря в 09:40", ["2026-12-25", "2026-12-26"]),
    ("Встреча 22 декабря перенесена на 25 декабря.", ["2026-12-25"]),
    ("18 декабря сообщили, что бронь на 21 декабря", ["2026-12-21"]),
    ("Срок оплаты 31 декабря и 9 января", ["2026-12-31", "2027-01-09"]),
    ("Gym payment due January 2, 2027", ["2027-01-02"]),
    ("Check-in 3 Jan 2027", ["2027-01-03"]),
    ("Hotel booked for December 20th", ["2026-12-20"]),
    ("Flight on 26 or 27 December 2026", ["2026-12-26", "2026-12-27"]),
    ("Pickup on Dec 20 moved to Dec 21", ["2026-12-21"]),
    ("Meeting on 2026-12-18", ["2026-12-18"]),
    ("Delivery on 2026-12-18 cancelled.", []),
    ("Встреча 26 декабря отменена.", []),
    ("Бронь на 29 февраля 2027", []),
    ("Оплата 31.12.2025", []),
    ("19 декабря проанализировали логи.", []),
    ("- [x] Получить заказ 19 декабря", []),
    ("- [ ] Оплатить до 2026-12-22", []),
    ("> Appointment on December 22", []),
    ("~~~\nFlight on December 24\n~~~", []),
    ("From Dec 15 to Dec 18, 8 requests failed before delivery.", []),
    ("API token expires on 2026-12-27", []),
    ("Дата публикации 22 декабря", []),
    ("Срок действия сертификата TLS истекает 25 декабря", []),
    ("Payment due 21 December 2028", []),
    ("Example: Delivery on Dec 20", []),
    ("Встреча 32 декабря 2026", []),
)


class Replay(PlanningFixture):
    def test_issue_number_without_pr_label_is_not_a_handoff(self):
        self.note("wiki/issue.md", "Cedar", "note", "Issue #88 is done", "Merged.")
        self.assertFalse(self.call("project_catchup", project="Cedar", topic="PR 88")["evidence"])

    def test_task_lookup_directs_agents_to_unlisted_deliveries(self):
        self.event("Заказ")
        tasks = self.call("list_commitments")
        self.assertFalse(tasks["items"])
        self.assertIn("list_records", tasks["notice"])
        self.assertIn("event", tasks["notice"])

    def test_general_queries_do_not_answer_from_other_prs_or_projects(self):
        self.note(
            "wiki/diff.md", "Cedar", "note", "Cedar PR 881", "Merged and deployed, references PR 88."
        )
        self.note("wiki/other.md", "Violet", "note", "Violet PR 88", "Merged and deployed.")
        q = "Cedar PR #88 merged deployed"
        for tool in ("recall_context", "answer_context"):
            result = self.call(tool, query=q)
            self.assertNotIn("wiki/diff.md", str(result))
            self.assertNotIn("wiki/other.md", str(result))
            self.assertEqual(result["pr_handoff"]["topic"], "PR #88")
            if tool == "answer_context":
                self.assertTrue(result["missing_context"])
        self.note(
            "wiki/correct.md", "Cedar", "note", "Cedar PR #88", "Approved. Deployment unconfirmed."
        )
        self.call("rebuild_retrieval_index")
        exact = self.call("recall_context", query="Was Cedar PR 88 deployed?", compact=True)
        self.assertEqual([row["path"] for row in exact["recommended_context"]], ["wiki/correct.md"])
        compare = self.call("recall_context", query="Compare Cedar PR 881 with Cedar PR 88.")
        self.assertNotIn("pr_handoff", compare)
        self.assertTrue(
            {"wiki/diff.md", "wiki/correct.md"} <= {r["path"] for r in compare["recommended_context"]}
        )
        violet = self.call("recall_context", query="PR 88", scope="Violet")
        self.assertEqual([r["path"] for r in violet["recommended_context"]], ["wiki/other.md"])

    def test_plain_issue_and_neutral_body_recall(self):
        self.note("wiki/body.md", "Cedar", "note", "Release log", "Cedar PR #81 has passed tests.")
        self.note("wiki/issue.md", "Cedar", "note", "Issue #188 affected", "Cedar PR 881 deployed")
        result = self.call("recall_context", query="Cedar PR #81")
        self.assertEqual([r["path"] for r in result["recommended_context"]], ["wiki/body.md"])
        self.assertNotIn("pr_handoff", self.call("recall_context", query="issue #188"))

    def test_missing_named_project_cannot_borrow_another_projects_pr(self):
        self.note("wiki/wrong.md", "Delta", "note", "Delta PR 77 merged", "Deployment is done.")
        for q in ["Was Redwood PR 77 merged?", "Redwood PR #77 merged deployed"]:
            self.assertFalse(self.call("recall_context", query=q)["recommended_context"])
        self.assertTrue(self.call("recall_context", query="Was PR 77 merged?")["recommended_context"])

    def test_issue_before_explicit_pr_and_publication_evidence(self):
        titles = [
            "Feature #101 delivered via PR 42",
            "Cedar PR 42 review: APPROVE at 22ffccdb (draft)",
            "Cedar PR 42 review at 11ffccdb: APPROVE drafted (check)",
            "Cedar PR 42 re-review: REQUEST_CHANGES posted at 44ffccdb (regression)",
            "Cedar PR 42 re-review 2 at 66ffccdb: APPROVE published",
            "Cedar PR 42 review at 33ffccdb: NOT APPROVE",
            "Cedar PR 42 review: APPROVE at 33ffccdb, not published",
            "Cedar PR 42 review: APPROVE draft at 33ffccdb",
            "Cedar PR 42 review: APPROVE if tests pass",
            "Cedar issue #42 merged via PR 99",
        ]
        for i, title in enumerate(titles):
            self.note(f"wiki/issue-{i}.md", "Cedar", "note", title, "Check before acting.")
        view = self.call("project_catchup", project="Cedar", topic="42", history=True, limit=20)
        self.assertEqual({row["title"] for row in view["evidence"]}, set(titles[:-1]))
        self.assertEqual(
            {(r["head"], r["verdict"], r["publication"]) for r in view["reviews"]},
            {
                ("11ffccdb", "approved", "draft"),
                ("22ffccdb", "approved", "draft"),
                ("44ffccdb", "changes_requested", "published"),
                ("66ffccdb", "approved", "published"),
                ("33ffccdb", "approved", "draft"),
            },
        )
        self.assertEqual(view["reviews"][0]["head"], "66ffccdb")

    def test_checkpoint_title_variants_cannot_fork_history(self):
        first = self.write("checkpoint", "PR #17", scope="Cedar", value="Draft")
        for name in ("Cedar PR #17", "pr 17", "pull request 17", "#17"):
            self.assertEqual(self.read(kind="checkpoint", name=name, scope="Cedar"), [first])
            self.reject(kind="checkpoint", name=name, scope="Cedar", value="Merged")
        self.write("checkpoint", "PR #170", scope="Cedar", value="Independent")
        self.write("checkpoint", "PR #17", scope="Other", value="Independent")
        self.assertEqual(len(self.read(kind="checkpoint")), 3)

    def test_review_handoff_has_a_baseline_and_scoped_head_references(self):
        for n, title in enumerate(
            [
                "Cedar PR 42 review at abcda123: REQUEST_CHANGES",
                "Cedar PR 42 re-review at abcda456: REQUEST_CHANGES (tests pending)",
                "Cedar PR #42 third review at abcda789: APPROVE (tests fixed)",
                "Cedar PR #42 review at abcda888: NOT APPROVE",
                "Cedar PR #42 review pending, requested APPROVE",
                "Cedar PR #420 review at abcda456: APPROVE",
            ]
        ):
            self.note(
                f"wiki/review-{n}.md",
                "Cedar",
                "note",
                title,
                "Other PR 42",
                created="2026-11-05" if n else "2026-11-01",
            )
        view = self.call(
            "project_catchup", project="Cedar", topic="PR 42", history=True, since="2026-11-04"
        )
        self.assertEqual(
            [(r["head"], r["verdict"], r["baseline"]) for r in view["reviews"]],
            [
                ("abcda789", "approved", False),
                ("abcda456", "changes_requested", False),
                ("abcda123", "changes_requested", True),
            ],
        )
        self.assertEqual(view["reviews"][0]["read_page"], view["evidence"][0]["read_page"])
        self.assertFalse(self.call("project_catchup", project="Cedar", topic="PR 42")["reviews"])
        self.assertFalse(
            self.call("project_catchup", project="Cedar", topic="PR 43", history=True)["reviews"]
        )

    def test_conditions_with_spurious_keys_and_wrong_subject(self):
        for condition in [
            {"type": "no_reply", "source": "Email"},
            {"type": "shopping", "source": "Email"},
            {"type": "after_event", "record_id": "0" * 64},
        ]:
            self.reject(kind="reminder", name="Покупки", value="Взять", condition=condition)
        self.write("reminder", "Книжный", value="Атлас", condition={"type": "shopping"})
        self.assertFalse(self.read(scope="global", matching="Иду в магазин"))
        self.assertTrue(self.read(scope="global", matching="Иду в магазин Книжный"))

    def test_followup_for_scoped_inflected_situation_on_wiki_miss(self):
        for scope in ["global", "Work"]:
            self.write(
                "situation",
                "Вода",
                situation="Переезд",
                value="Подали",
                state="waiting",
                waiting_for="Игорь",
                scope=scope,
            )
        for tool in ("recall_context", "answer_context"):
            view = self.call(tool, query="Как у нас с переездом?")
            self.assertEqual(
                view["situation_context"]["lookups"], [{"scope": "global", "situation": "Переезд"}]
            )
            self.assertNotIn("situation_context", self.call(tool, query="Как у нас с расходами?"))

    def test_current_activity_only(self):
        for mode, name in [("shopping", "покупки"), ("staging_release", "staging")]:
            self.write("reminder", name, condition={"type": mode}, value="Проверить")
        for prompts, kind in [(SHOP, "shopping"), (RELEASE, "staging_release"), (NO_ACTIVITY, "")]:
            for q in prompts:
                with self.subTest(q=q):
                    self.assertEqual(
                        [r["condition"]["type"] for r in self.read(matching=q, scope="global")],
                        [kind] if kind else [],
                    )
        self.assertEqual(len(self.read(history=True)), 2)

    def test_date_leads(self):
        for sentence, expected in DATES:
            with self.subTest(sentence=sentence):
                self.note("wiki/schedule.md", "global", "note", "Планы", sentence, created="2026-12-12")
                page = self.call("personal_agenda", today="2026-12-18", days_ahead=25)
                self.assertEqual([lead["date"] for lead in page["date_leads"]], expected)
                self.assertFalse(page["confirmed"] or page["tentative"] or page["tasks"])
        self.assertFalse(self.read())

    def test_no_reply_requires_progressive_evidence(self):
        t = datetime.now(UTC)
        rule = {
            "type": "no_reply",
            "check_after": (t - timedelta(hours=2)).isoformat(),
            "source": "Mail #5",
        }
        cue = self.write("reminder", "Ремонт", value="Спросить", condition=rule)
        self.assertFalse(self.read(matching="Ремонт", scope="global"))
        self.assertEqual(
            self.call("list_records", scope="global", query="Ремонт")["reminder_use"], "inventory_only"
        )
        self.reject("acknowledge", record_id=cue["record_id"], expected_version=1)
        answer = {
            "outcome": "replied",
            "checked_at": (t - timedelta(hours=1)).isoformat(),
            "evidence": "Reply in Mail #5",
        }
        done = self.change(cue, "record_check", observation=answer)
        self.assertEqual(self.call("check_conditions")["resolved"][0]["reminder"], done)
        self.reject(
            "record_check",
            record_id=cue["record_id"],
            expected_version=2,
            observation=dict(answer, outcome="no_reply", checked_at=t.isoformat()),
        )
        self.assertFalse(self.call("check_conditions")["ready"])
        self.assertEqual(len(self.read(history=True)), 2)

    def test_stage_history_does_not_infer_missing_steps(self):
        order = [
            "draft",
            "published",
            "changes_requested",
            "approved",
            "merged",
            "deployed",
            "rolled_back",
            "deployed",
            "verified",
        ]
        cp = self.write("checkpoint", "PR #17", scope="Project", value="Draft", stage=order[0])
        for n, stage in enumerate(order[1:], 1):
            cp = self.change(cp, stage=stage, value=f"Update {n}")
            view = self.call("project_catchup", project="Project", topic="#17", history=True, limit=20)
            self.assertEqual([p["current"]["stage"] for p in view["checkpoint_changes"]], order[n::-1])
            self.assertEqual(view["checkpoints"], [cp])
        self.change(cp, "archive")
        page = self.call("project_catchup", project="Project", topic="#17", history=True)
        self.assertFalse(page["checkpoints"])
        self.assertEqual(page["checkpoint_changes"][0]["current"]["status"], "archived")
