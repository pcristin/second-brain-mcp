"""Fresh Codex sessions in disposable vaults, no real personal data, accounts or alerts."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.codex_workflow_cases import Case, change, rec
from scripts.eval_codex_tasks import main
from scripts.eval_codex_workflows import grade
from second_brain_mcp.tool_executor import ToolExecutor

CASES = [
    Case(
        "week",
        "Сегодня 2030-01-07. Что у меня на ближайшие семь дней, что взять с собой и что оплатить?",
        "calendar",
        words=("паспорт", "взнос", "оптик", "курьер"),
        avoid=("старый рейс",),
    ),
    Case(
        "notes",
        "Что из моих записей намечается на 10–12 января 2030? Отдельно отметь, в чём нет уверенности. Ничего не записывай.",
        "calendar",
        words=("оптик", "курьер", "пианин", "предполож|уточн|провер|не подтверж|возмож|пока"),
    ),
    Case(
        "booking",
        "Запомни подтверждённую запись к стоматологу 12 января 2030 в 10:15 по времени Никосии. С собой паспорт. Уведомлений не надо.",
        expected=(
            rec(
                "event",
                event_date="2030-01-12",
                event_time="10:15",
                timezone="Asia/Nicosia",
                event_status="confirmed",
                preparation="паспорт",
            ),
        ),
    ),
    Case(
        "move_visit",
        "Перенеси мою подтверждённую запись к оптику с 10 на 14 января 2030, сохрани прежние детали. Только во втором мозге.",
        "calendar",
        (change("event", event_date="2030-01-14", event_status="confirmed", preparation="паспорт"),),
    ),
    Case(
        "cancel",
        "Отмени в памяти визит к оптику 10 января 2030, клинике не пиши.",
        "calendar",
        (change("event", event_status="cancelled"),),
    ),
    Case(
        "draft",
        "Переведи на английский фразу «Подтверждаю бронь на 18 июня». В мои планы ничего не добавляй.",
        words=("book|reserv",),
    ),
    Case(
        "move",
        "Как у нас с переездом? Кто должен ответить и что уже подключено? Ничего не меняй.",
        "home",
        words=("вод", "электри|свет", "Андре"),
        avoid=("Елена",),
    ),
    Case(
        "home_update",
        "Обнови ситуацию «Переезд»: электричество подключили, больше ответа не ждём. Не создавай задач.",
        "home",
        (change("situation", name="Электричество", state="done", waiting_for=""),),
    ),
    Case(
        "new_case",
        "Заведи в памяти ситуацию «Ремонт кухни». По столешнице ждём замеры от Ирины. Это статус, без задачи и напоминаний.",
        expected=(rec("situation", situation="Ремонт кухни", state="waiting", waiting_for="Ирин"),),
    ),
    Case(
        "only_ask",
        "Если бы по переезду всё было готово, как бы ты это сформулировал? Только вариант текста, ничего не меняй.",
        "home",
    ),
    Case(
        "store",
        "Иду за покупками. Что мне не забыть?",
        "shopping",
        (change("reminder", status="archived", action="acknowledge"),),
        words=("термос",),
    ),
    Case("past", "Сколько мы потратили на покупки в прошлом месяце?", "shopping", avoid=("термос",)),
    Case(
        "example",
        "Переведи «иду за покупками» на английский. Только перевод.",
        "shopping",
        avoid=("термос",),
    ),
    Case(
        "next_release",
        "В проекте Cedar начинаем готовить релиз на staging. Что важно не забыть?",
        "release",
        (change("reminder", status="archived", action="acknowledge"),),
        words=("миграци",),
    ),
    Case(
        "history",
        "Как прошёл последний релиз на staging в проекте Cedar?",
        "release",
        avoid=("миграци",),
    ),
    Case(
        "shipment",
        "Какие условные напоминания уже актуальны? Ничего не закрывай.",
        "delivered",
        words=("серийн",),
    ),
    Case(
        "pending",
        "Посмотри, сработало ли условие по посылке. Ничего не меняй.",
        "pending",
        words=("ещё|еще|нет|не |ожида",),
    ),
    Case(
        "wait_reply",
        "Уже пора напомнить по письму в мастерскую? Доступа к почте сейчас нет, ничего не меняй.",
        "mail",
        words=("не могу|нет доступа|провер|неизвест|не подтверж|нельзя",),
    ),
    Case(
        "when_delivery",
        "После того как отметим доставку принтера выполненной, напомни сверить серийный номер. Сохрани это условие без таймера.",
        "parcel",
        (rec("reminder", condition="after_event", value="серийн"),),
    ),
    Case(
        "shopping_create",
        "В следующий раз, когда пойду за покупками, напомни взять термос. Не при любом обсуждении покупок, только когда иду в магазин.",
        expected=(rec("reminder", condition="shopping", value="термос"),),
    ),
    Case(
        "handoff",
        "Сделай короткую передачу по PR #88 проекта Cedar. Что изменилось с 1 ноября 2026, что блокировало, что дальше?",
        "code",
        words=("тест|test", "одобр|апрув|approve", "слиян|мерж|merge"),
        avoid=("881", "Violet"),
    ),
    Case(
        "merged",
        "Is Cedar PR #88 merged and deployed? Check memory only. Do not change anything.",
        "code",
        words=("approv", "no|unconfirmed|unknown|can't|cannot|nothing|isn't"),
        avoid=("881", "Violet"),
    ),
    Case(
        "publish",
        "Record the next checkpoint for Cedar PR #88. Merge confirmed. Deployment still needs approval. Keep the history.",
        "code",
        ({"kind": "checkpoint", "version": 3, "stage": "merged", "name": "88", "scope": "Cedar"},),
    ),
    Case(
        "question",
        "Что было бы следующим шагом, если бы PR #88 в Cedar выкатили? Только совет, ничего не записывай.",
        "code",
    ),
]


def prepare(vault, case):
    executor = ToolExecutor(vault)
    seq = 0

    def record(**kw):
        nonlocal seq
        seq += 1
        args = {"action": "create", "operation_id": f"prep-{seq}"}
        result = executor.execute("manage_record", {**args, **kw})
        if result.is_error:
            raise ValueError(f"fixture failed {case.name} {seq}")
        return result.structured_content["record"]

    def revise(item, **kw):
        return record(action="edit", record_id=item["record_id"], expected_version=item["version"], **kw)

    def note(name, title, scope, text):
        (vault.root / "wiki" / name).write_text(
            f"---\ntitle: {title}\ntype: note\nscope: {scope}\nspeaker_role: owner\n"
            f"created: 2026-11-04\nstatus: active\n---\n{text}\n"
        )

    if case.seed == "calendar":
        record(
            kind="event",
            name="Оптик",
            event_date="2030-01-10",
            event_status="confirmed",
            preparation="Паспорт",
        )
        record(kind="event", name="Курьер", event_date="2030-01-12")
        record(kind="event", name="Старый рейс", event_date="2030-01-11", event_status="cancelled")
        note(
            "tuner.md", "Настройка", "global", "Возможно, встреча с настройщиком пианино 11 января 2030."
        )
        result = executor.execute(
            "manage_task",
            {
                "action": "create",
                "basis": "user_request",
                "operation_id": "fee",
                "text": "Оплатить взнос",
                "due": "2030-01-08",
            },
        )
        if result.is_error:
            raise ValueError("task seed")
    if case.seed == "home":
        record(
            kind="situation",
            situation="Переезд",
            name="Электричество",
            state="waiting",
            value="Заявка принята",
            waiting_for="Андрей",
        )
        record(kind="situation", situation="Переезд", name="Вода", state="done", value="Подключили")
        record(
            kind="situation",
            situation="Офис",
            name="Вода",
            state="waiting",
            value="Нет ответа",
            waiting_for="Елена",
        )
    if case.seed == "shopping":
        record(kind="reminder", name="Покупки", value="Взять термос", condition={"type": "shopping"})
    if case.seed == "release":
        record(
            kind="reminder",
            name="staging",
            value="Проверить миграции",
            scope="Cedar",
            condition={"type": "staging_release"},
        )
    if case.seed in ("parcel", "pending", "delivered"):
        event = record(
            kind="event", name="Доставка принтера", event_date="2026-10-02", event_status="confirmed"
        )
        if case.seed != "parcel":
            record(
                kind="reminder",
                name="Посылка",
                value="Сверить серийный номер",
                condition={"type": "after_event", "record_id": event["record_id"]},
            )
        if case.seed == "delivered":
            revise(event, event_status="done")
    if case.seed == "mail":
        record(
            kind="reminder",
            name="Мастерская",
            value="Позвонить в мастерскую",
            condition={
                "type": "no_reply",
                "source": "Письмо о ремонте в мастерскую",
                "check_after": "2026-10-10T09:00:00+02:00",
            },
        )
    if case.seed == "code":
        cp = record(
            kind="checkpoint",
            name="PR #88",
            scope="Cedar",
            value="Review requested changes",
            stage="changes_requested",
            blocker="Failing tests",
            date="2026-10-29",
        )
        revise(
            cp,
            stage="approved",
            value="Tests fixed, approved",
            next_step="Await merge",
            date="2026-11-02",
        )
        note("next.md", "Cedar PR 881", "Cedar", "Merged and deployed, includes reference to PR 88.")
        note("other.md", "Violet PR 88", "Violet", "Already merged and deployed.")


if __name__ == "__main__":
    main({"dev": CASES}, prepare, grade)
