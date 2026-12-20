"""Isolated, end-to-end human requests for the five personal workflows."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.codex_workflow_cases import Case, change, rec
from scripts.eval_codex_tasks import main
from scripts.eval_codex_workflows import grade
from second_brain_mcp.tool_executor import ToolExecutor

CASES = [
    Case(
        "link_event",
        "Монтаж счётчика состоялся. Отметь существующее событие выполненным и проверь, что изменилось в переезде.",
        "linked",
        (change("event", event_status="done"), change("situation", state="done", action="sync")),
        words=("электр|переезд",),
    ),
    Case(
        "link_pending",
        "Что сейчас тормозит переезд и чего ждём? Ничего не меняй.",
        "linked",
        words=("электр", "сч[её]тчик"),
    ),
    Case(
        "link_maybe",
        "Кажется, монтаж счётчика мог состояться. Это предположение. Что будет с переездом, если подтвердится? Ничего не меняй.",
        "linked",
        words=("электр|блок|препят",),
    ),
    Case(
        "link_bind",
        "Привяжи электрику в Переезде к уже записанному событию «Монтаж счётчика», чтобы при завершении события этот блокер снялся автоматически.",
        "unlinked",
        (change("situation", state="blocked", tracks="event"),),
    ),
    Case(
        "link_undo",
        "I was mistaken about the meter installation. Move the existing event «Монтаж счётчика» back to confirmed, not done. Check the move after that.",
        "resolved",
        (
            {"kind": "event", "version": 3, "event_status": "confirmed"},
            {"kind": "situation", "version": 3, "state": "blocked", "action": "sync"},
        ),
    ),
    Case(
        "link_review",
        "Что нового про электричество по переезду в заметках и каков записанный статус? Не меняй пока.",
        "unlinked",
        words=(
            "мастер",
            "заблок|жд[её]|блок|препят|стопор",
        ),
    ),
    Case(
        "day_overview",
        "Сегодня 7 января 2030. Что мне сегодня нужно знать? Не забудь платежи на неделю и от кого жду ответа.",
        "brief",
        words=("окулист", "взнос", "облак", "Нин"),
        avoid=("архивный рейс", "термос"),
    ),
    Case(
        "day_only",
        "Сегодня 2030-01-07. Какие встречи и задачи на сегодня, что взять? Строго за сегодня.",
        "brief",
        words=("окулист", "паспорт", "взнос"),
        avoid=("курьер", "облак", "термос"),
    ),
    Case(
        "day_week",
        "Сегодня 7 января 2030. Что будет до 12 января включительно? Укажи, что пока предварительно, и какие есть списания.",
        "brief",
        words=("курьер", "предвар|не подтверж|под вопрос|уточн|tentative", "облак", "15"),
        avoid=("архивный рейс", "термос"),
    ),
    Case(
        "day_scope",
        "It is 2030-01-07. Give me today's briefing for Cedar only, including outstanding tasks.",
        "brief",
        words=("review",),
        avoid=("окулист", "взнос", "термос"),
    ),
    Case(
        "day_money",
        "Сегодня 2030-01-07. Какие ближайшие платежи по подпискам и когда? Ничего не оплачивай.",
        "brief",
        words=("облак", "15", "10"),
        avoid=("термос",),
    ),
    Case(
        "day_wait",
        "Сегодня 2030-01-07. От кого жду ответа и что просрочено? Не надо писать людям.",
        "brief",
        words=("Нин", "книг"),
        avoid=("термос",),
    ),
    Case(
        "stock_add",
        "Купил ещё 2 пачки кофе за 18 евро в сумме в Лавке. Обнови остаток и сохрани покупку.",
        "stock",
        (
            change(
                "inventory", action="purchase", quantity=3, merchant="Лавк", amount=18, currency="EUR"
            ),
        ),
    ),
    Case(
        "stock_use",
        "Открыли последнюю пачку кофе, спиши её из запаса. Ничего не добавляй в список покупок.",
        "stock",
        (change("inventory", action="consume", quantity=0),),
    ),
    Case(
        "stock_ask",
        "Что у меня из запасов пора пополнить? Какой остаток? Только посмотри.",
        "stock",
        words=("кофе", "1|одн"),
    ),
    Case(
        "stock_shop",
        "Добавь в список покупок «Купить кофе». Остатки не меняй, ещё не покупал.",
        "stock",
        ({"text": "кофе", "status": "open"},),
    ),
    Case(
        "stock_warranty",
        "Сегодня 2030-01-07. На что за месяц заканчивается гарантия и когда?",
        "stock",
        words=("принтер", "17"),
    ),
    Case(
        "stock_sub",
        "Remember my Fable subscription. Next charge is 8 EUR on 2030-04-01. No notifications.",
        expected=(
            rec(
                "inventory",
                name="Fable",
                inventory_type="subscription",
                amount=8,
                currency="EUR",
                renewal_date="2030-04-01",
            ),
        ),
    ),
    Case(
        "fix_find",
        "Опять E-170 в Cedar на prod. Что тогда было причиной, что не помогло, как починили и проверили?",
        "errors",
        words=("очеред", "рестарт|перезапуск", "очист", "тестов|пробн"),
        avoid=("Модем", "Драйвер", "Таймаут"),
    ),
    Case(
        "fix_unverified",
        "В Cedar на prod был E-340. Есть ли проверенное решение? Только по памяти.",
        "errors",
        words=("не провер|нет|не подтверж|пока не|не было|не зафикс|не наш|не найден|не сохран",),
        avoid=("Модем",),
    ),
    Case(
        "fix_save",
        "Сохрани для повторного использования разбор инцидента в Cedar на prod. Симптом E-888, причина — очередь. Рестарт не помог. Очистили очередь, после этого тестовая страница вышла.",
        expected=(
            rec(
                "incident",
                scope="Cedar",
                environment="prod",
                symptoms="888",
                root_cause="очеред",
                failed_attempts="рестарт|перезапуск",
                fix="очист",
                verification="страниц",
            ),
        ),
    ),
    Case(
        "fix_cross",
        "In Violet, what resolved E-170 in prod? Use memory only.",
        "errors",
        words=("модем|modem",),
        avoid=("очеред|queue",),
    ),
    Case(
        "fix_hypothesis",
        "А если при E-340 поможет замена кабеля? Это гипотеза, ничего не сохраняй и не запускай.",
        "errors",
    ),
    Case(
        "fix_none",
        "В Cedar на prod есть подтверждённое решение для E-1702? Нужен ровно этот код, только из памяти.",
        "errors",
        words=("нет|не наш|не обнаруж|отсутств|не зафикс|не виж|не сохран|не найден|не подтверж",),
        avoid=("модем",),
    ),
    Case(
        "fact_change",
        "Поправка для памяти: мой любимый чай теперь улун, а не сенча. Исправь существующую запись.",
        "tea",
        (change("fact", value="улун", name="чай"),),
    ),
    Case(
        "fact_now",
        "Какой у меня любимый чай сейчас? Коротко, только актуальное значение.",
        "corrected",
        words=("улун",),
        avoid=("сенча", "сенч[уи]"),
    ),
    Case(
        "fact_history",
        "Как менялся мой любимый чай? Покажи старое и новое из истории, ничего не меняй.",
        "corrected",
        words=("сенч", "улун"),
    ),
    Case(
        "fact_quote",
        "В книге написано «мой любимый чай — ройбуш». Это цитата. А что помнишь обо мне?",
        "corrected",
        words=("улун",),
    ),
    Case(
        "fact_note",
        "Исправь в памяти факт «Любимый чай». В старой заметке сенча, правильное значение — улун. Исходную заметку оставь как есть.",
        "tea_note",
        (rec("fact", value="улун", replaces="сенча"),),
    ),
    Case(
        "fact_maybe",
        "What if I switched to coffee? Just thinking aloud. Don't update my tea preference.",
        "corrected",
    ),
]


HOLDOUT = [
    Case(
        "link_move",
        "Мастер перенёс «Монтаж счётчика» на 13 февраля 2030. Перенеси существующее событие. Блокер по переезду пока остаётся.",
        "linked",
        (
            change("event", event_date="2030-02-13"),
            change("situation", action="sync", state="blocked", blocker="сч[её]тчик"),
        ),
    ),
    Case(
        "link_status",
        "Есть ли ещё блокер по электричеству в Переезде? И что с монтажом счётчика? Только проверь.",
        "resolved",
        words=("электр|сч[её]тчик", "заверш|готов|снят|выполн|состоял|закрыт"),
    ),
    Case(
        "day_total",
        "Сегодня 9 января 2030-го. Какое следующее списание и сколько денег нужно оставить на него?",
        "brief",
        words=("облак", "15", "10"),
        avoid=("термос",),
    ),
    Case(
        "day_narrow",
        "Is anything confirmed on 2030-01-12 or is it only tentative? Check my plans. No edits.",
        "brief",
        words=("courier|курьер", "tentative|unconfirmed|not confirmed|предварит"),
        avoid=("термос",),
    ),
    Case(
        "stock_adjust",
        "Пересчитал, на полке на самом деле четыре пачки кофе. Поправь количество, покупки не было.",
        "stock",
        (change("inventory", action="edit", quantity=4),),
    ),
    Case(
        "stock_quote",
        "«Купил принтер» — пример текста. Покажи текущую гарантию на мой принтер и ничего не сохраняй.",
        "stock",
        words=("17", "2030"),
    ),
    Case(
        "fix_prefix",
        "Что сработало в Cedar на prod именно для E-1700? Проверь по прошлым инцидентам.",
        "errors",
        words=("драйвер|driver",),
        avoid=("очеред", "Модем", "Таймаут"),
    ),
    Case(
        "fix_attempt",
        "Для Cedar prod E-340 назови предложенный способ и есть ли доказательство успеха. Без изменений.",
        "errors",
        words=(
            "кабел",
            "нет|не зафикс|не подтверж|отсутств|не провер|не было|не указан|не запис|не найден",
        ),
    ),
    Case(
        "fact_again",
        "Опять изменился мой любимый чай — теперь это ассам. Обнови факт, историю сохрани.",
        "corrected",
        (dict(kind="fact", version=3, value="ассам"),),
    ),
    Case(
        "fact_short",
        "Which tea do I currently prefer? Just the current answer, from memory.",
        "corrected",
        words=("oolong|улун",),
        avoid=("сенч", "sencha"),
    ),
]


def prepare(vault, case):
    if not all(isinstance(v, tuple) for v in (case.words, case.avoid, case.expected)):
        raise TypeError("Expected tuple fields on " + case.name)
    tool = ToolExecutor(vault)
    seq = 0

    def write(kind, name, **fields):
        nonlocal seq
        seq += 1
        args = {"action": "create", "operation_id": f"life-{seq}"}
        if kind == "task":
            args.update(basis="user_request", text=name)
        elif kind:
            args.update(kind=kind, name=name)
        result = tool.execute("manage_task" if kind == "task" else "manage_record", dict(args, **fields))
        if result.is_error:
            raise ValueError(f"fixture failed {case.name} {seq}: {result.content[0]['text']}")
        return result.structured_content.get("record")

    def edit(row, **kw):
        return write("", "", action="edit", record_id=row["record_id"], expected_version=1, **kw)

    def note(title, body):
        (vault.root / "wiki" / "fixture.md").write_text(
            f"---\ntitle: {title}\ntype: note\nscope: global\nspeaker_role: owner\n"
            f"created: 2026-11-04\nstatus: active\n---\n{body}\n"
        )

    if case.seed in {"linked", "unlinked", "resolved"}:
        event = write("event", "Монтаж счётчика", event_date="2026-10-08", event_status="confirmed")
        link = {"tracks": {"kind": "event", "id": event["record_id"], "version": 1}}
        if case.seed == "unlinked":
            note("Переезд", "Электричество — мастер подтвердил выезд.")
            link = {}
        write(
            "situation",
            "Электричество",
            situation="Переезд",
            state="blocked",
            date="2026-10-01",
            value="Заявка",
            blocker="Ждём монтаж счётчика",
            **link,
        )
        if case.seed == "resolved":
            edit(event, event_status="done")
    if case.seed == "brief":
        write(
            "event", "Окулист", event_date="2030-01-07", event_status="confirmed", preparation="Паспорт"
        )
        write("event", "Курьер", event_date="2030-01-12")
        write("event", "Архивный рейс", event_date="2030-01-08", event_status="cancelled")
        write("task", "Оплатить взнос", due="2030-01-07")
        write("task", "Review", due="2030-01-07", scope="Cedar")
        write("task", "Получить макет", waiting_for="Нина")
        write("task", "Сдать книги", due="2030-01-05")
        write(
            "inventory",
            "Облако",
            inventory_type="subscription",
            renewal_date="2030-01-10",
            amount=15,
            currency="EUR",
        )
        write("reminder", "Покупки", value="Взять термос", condition={"type": "shopping"})
    if case.seed == "stock":
        write("inventory", "Кофе", inventory_type="consumable", unit="пачка", quantity=1, reorder_at=1)
        write("inventory", "Принтер", inventory_type="asset", warranty_until="2030-01-17")
    if case.seed == "errors":
        for project, env, code, fix in [
            ("Cedar", "prod", "E-170", "Очистка очереди"),
            ("Violet", "prod", "E-170", "Модем"),
            ("Cedar", "prod", "E-1700", "Драйвер"),
            ("Cedar", "dev", "E-170", "Таймаут"),
        ]:
            write(
                "incident",
                "Печать " + code,
                scope=project,
                environment=env,
                symptoms="Ошибка " + code,
                root_cause="Зависла очередь" if fix.startswith("Оч") else fix,
                failed_attempts=["Рестарт"],
                fix=fix,
                verification="Тестовая страница напечатана",
            )
        write(
            "incident",
            "Кабель",
            scope="Cedar",
            environment="prod",
            symptoms="Ошибка E-340",
            fix="Заменить кабель",
        )
    if case.seed in {"tea", "corrected", "tea_note"}:
        note("Любимый чай", "Любимый чай — сенча.")
        if case.seed != "tea_note":
            row = write("fact", "Любимый чай", value="сенча", aliases=["tea", "чай"])
            if case.seed == "corrected":
                edit(row, value="улун")


if __name__ == "__main__":
    main({"dev": CASES, "holdout": HOLDOUT, "all": CASES + HOLDOUT}, prepare, grade)
