"""120 deterministic scenarios. Each gets an empty temporary vault and the MCP executor."""

from datetime import date, timedelta
from itertools import product

from second_brain_mcp.personal_records import day
from tests.test_personal_planning import PlanningFixture


def when(n):
    return (date.fromisoformat(day()) + timedelta(days=n)).isoformat()


def scenarios(cls, rows):
    for i, values in enumerate(rows, 1):

        def run(self, args=values):
            self.replay(*args)

        run.__name__ = f"test_{i:02d}"
        run.__doc__ = str(values)
        setattr(cls, run.__name__, run)
    if i != 24:
        raise ValueError(cls.__name__)


class Links(PlanningFixture):
    def replay(self, state, transition):
        source = self.event("Счётчик", scope="Home")
        fields = {"blocked": {"blocker": "Осмотр"}, "waiting": {"waiting_for": "Игорь"}, "open": {}}[
            state
        ]
        link = {"kind": "event", "id": source["record_id"], "version": 1}
        row = self.write(
            "situation",
            "Электричество",
            scope="Home",
            situation="Переезд",
            state=state,
            value="Заявка",
            next_step="Спросить",
            tracks=link,
            **fields,
        )
        control = self.write(
            "situation",
            "Электричество",
            scope="Other",
            situation="Переезд",
            state="open",
            value="Заявка",
        )
        if transition == "manual":
            self.change(row, value="Другой договор")
        if transition == "other":
            source = self.event("Вода", scope="Home")
        fields_for_event = {
            "reschedule": {"event_date": "2031-09-30"},
            "cancel": {"event_status": "cancelled"},
            "rename": {"name": "Вода"},
            "archive": {},
        }.get(transition, {"event_status": "done"})
        new = self.change(source, "archive" if transition == "archive" else "edit", **fields_for_event)
        if transition == "undo":
            self.change(new, event_status="confirmed")
        active = self.read(record_id=row["record_id"])[0]
        self.assertEqual(self.read(record_id=control["record_id"], history=True), [control])
        self.assertEqual(active["state"], "done" if transition == "done" else state)
        self.assertEqual("tracks" in active, transition not in {"manual", "rename", "archive"})
        if transition == "done":
            self.assertFalse({"blocker", "waiting_for", "next_step"} & active.keys())
        else:
            self.assertEqual(active["next_step"], "Спросить")
            for k, v in fields.items():
                self.assertEqual(active[k], v)
        self.assertEqual(active["version"], {"other": 1, "undo": 3}.get(transition, 2))


scenarios(
    Links,
    product(
        ("open", "waiting", "blocked"),
        ("done", "undo", "reschedule", "cancel", "rename", "archive", "manual", "other"),
    ),
)


class Day(PlanningFixture):
    def replay(self, kind, distance, section):
        extra = {}
        if kind == "task":
            extra = {"due": when(distance)} if distance is not None else {}
            self.task("open", "Обменять билет", **extra)
        elif kind == "waiting":
            self.task("wait", "Уточнить адрес", waiting_for="Курьер", due=when(distance))
        elif kind in ("confirmed", "tentative", "cancelled", "done"):
            self.write("event", "Пломба", scope="Cedar", event_status=kind, event_date=when(distance))
        elif kind == "period":
            self.write("event", "Отпуск", scope="Cedar", event_date=when(-2), end_date=when(distance))
        elif kind in ("blocked", "reply"):
            fields = (
                {"state": "blocked", "blocker": "Смета"}
                if kind == "blocked"
                else {"state": "waiting", "waiting_for": "Игорь"}
            )
            self.write("situation", "Окно", situation="Ремонт", scope="Cedar", value="Замена", **fields)
        elif kind == "warranty":
            self.write(
                "inventory",
                "Чайник",
                scope="Cedar",
                inventory_type="asset",
                warranty_until=when(distance),
            )
        elif kind == "renew":
            self.write(
                "inventory",
                "Music",
                scope="Cedar",
                inventory_type="subscription",
                renewal_date=when(distance),
            )
        elif kind == "shopping":
            self.write(
                "reminder", "Сыр", value="Проверить сыр", scope="Cedar", condition={"type": "shopping"}
            )
        elif kind == "check":
            self.write(
                "reminder",
                "Доставка",
                value="Спросить",
                scope="Cedar",
                condition={
                    "type": "no_reply",
                    "source": "Invoice",
                    "check_after": "2025-11-01T08:00:00+00:00",
                },
            )
        self.task("other", "В другом проекте", scope="Violet", due=day())
        before = self.read(history=True)
        brief = self.call("daily_briefing", today=day(), scope="Cedar", days_ahead=7)
        found = {k: len(v) for k, v in brief.items() if isinstance(v, list) and v}
        self.assertEqual(found, {k: 1 for k in section.split()})
        agenda = self.call("personal_agenda", today=day(), scope="Cedar", days_ahead=7)
        for key in ("confirmed", "tentative", "payments", "warranties", "date_leads"):
            self.assertEqual(agenda[key], brief[key])
        self.assertEqual(self.read(history=True), before)
        self.assertEqual(brief["scheduling"], "not_performed")
        self.assertFalse(brief["partial"])


scenarios(
    Day,
    [
        ("task", -1, "overdue"),
        ("task", 0, "due_today"),
        ("task", 7, "upcoming"),
        ("task", 8, ""),
        ("task", None, "undated"),
        ("waiting", 0, "due_today waiting"),
        ("waiting", 20, "waiting"),
        ("confirmed", 0, "confirmed"),
        ("tentative", 7, "tentative"),
        ("cancelled", 0, ""),
        ("done", 0, ""),
        ("confirmed", 8, ""),
        ("period", -1, ""),
        ("period", 0, "tentative"),
        ("reply", None, "waiting_on"),
        ("blocked", None, "blocked"),
        ("warranty", -1, ""),
        ("warranty", 7, "warranties"),
        ("warranty", 8, ""),
        ("renew", 0, "payments"),
        ("renew", 7, "payments"),
        ("renew", 8, ""),
        ("shopping", None, ""),
        ("check", None, "needs_check"),
    ],
)


class Stock(PlanningFixture):
    def replay(self, action, qty, expected):
        c = self.write(
            "inventory",
            "Кофе",
            inventory_type="consumable",
            quantity=1,
            unit="кг",
            reorder_at=0.5,
            aliases=["Coffee"],
            purchased_on=when(-5),
            amount=8,
            currency="EUR",
        )
        fields = {"quantity": qty}
        if action == "unit":
            fields["unit"] = "г"
            action = "purchase"
        if action == "missing_amount":
            fields["currency"] = "EUR"
            action = "purchase"
        if action == "earlier":
            fields["purchased_on"] = when(-10)
            action = "purchase"
        if expected is None:
            self.reject(action, record_id=c["record_id"], expected_version=1, **fields)
            self.assertEqual(self.read(history=True), [c])
            return
        if action == "archive":
            fields = {}
        if action == "purchase":
            fields.update(amount=10, currency="EUR", merchant="Cafe")
        updated = self.change(c, action, **fields)
        v = self.call("inventory_status", today=day(), query="coffee")
        self.assertEqual(updated["quantity"], expected)
        self.assertEqual(v["items"], [] if action == "archive" else [updated])
        self.assertEqual(bool(v["low_stock"]), expected <= 0.5 and action != "archive")
        self.assertEqual(
            [r["quantity"] for r in v["purchases"]], ([qty] if action == "purchase" else []) + [1]
        )
        recent = self.call("inventory_status", today=day(), since=day())
        self.assertEqual(len(recent["purchases"]), int(action == "purchase"))
        self.assertFalse(self.call("list_commitments")["items"])


scenarios(
    Stock,
    [
        ("purchase", 1, 2),
        ("purchase", 0.1, 1.1),
        ("purchase", 0.01, 1.01),
        ("purchase", 900, 901),
        ("purchase", 0, None),
        ("purchase", -2, None),
        ("purchase", 10**15, None),
        ("consume", 0.6, 0.4),
        ("consume", 0.5, 0.5),
        ("consume", 0.1, 0.9),
        ("consume", 1, 0),
        ("consume", 0, None),
        ("consume", -1, None),
        ("consume", 1.01, None),
        ("edit", 0, 0),
        ("edit", 0.5, 0.5),
        ("edit", 7, 7),
        ("edit", 1, None),
        ("edit", -2, None),
        ("unit", 1, None),
        ("missing_amount", 2, None),
        ("earlier", 1, None),
        ("archive", 0, 1),
        ("consume", 0.49, 0.51),
    ],
)


class Fixes(PlanningFixture):
    def replay(self, query, scope, env, verified, unverified):
        for s, e, code, label in [
            ("Cedar", "prod", "E-170", "Queue"),
            ("Cedar", "dev", "E-170", "Driver"),
            ("Cedar", "prod", "E-1700", "Cable"),
            ("Violet", "prod", "E-170", "Printer"),
            ("global", "home", "F42", "Scanner"),
        ]:
            self.write(
                "incident",
                label,
                scope=s,
                environment=e,
                symptoms=code + " spooler stalled",
                failed_attempts=["Restart"],
                fix=label,
                verification="Test printed",
            )
        self.write(
            "incident", "WiFi", scope="Cedar", environment="prod", symptoms="E-340 timeout", fix="Retry"
        )
        self.write("incident", "Сканер", scope="Cedar", environment="prod", symptoms="пропала сеть")
        hidden = self.write(
            "incident",
            "Old",
            scope="Cedar",
            environment="prod",
            symptoms="E-170",
            fix="Reboot",
            verification="OK",
        )
        self.change(hidden, "archive")
        before = self.read(history=True)
        opts = {"scope": scope} if scope else {}
        r = (
            self.call("troubleshoot", query=query, environment=env, **opts)
            if env
            else self.call("troubleshoot", query=query, **opts)
        )
        for key, labels in [("verified", verified), ("unverified", unverified)]:
            self.assertEqual(sorted(row["name"] for row in r[key]), sorted(labels.split()))
        self.assertTrue(all(row["failed_attempts"] == ["Restart"] for row in r["verified"]))
        self.assertEqual(self.read(history=True), before)


scenarios(
    Fixes,
    [
        ("Ошибка E-170", "Cedar", "prod", "Queue", ""),
        ("e-170", "Cedar", "DEV", "Driver", ""),
        ("E-170 снова", "Violet", "prod", "Printer", ""),
        ("E-170", "Cedar", "", "Queue Driver", ""),
        ("Как чинили E-1700?", "Cedar", "prod", "Cable", ""),
        ("E-1700", "Cedar", "dev", "", ""),
        ("E-170", "Cedar", "stage", "", ""),
        ("Что помогло E-170?", "", "", "", ""),
        ("E-1701", "Cedar", "", "", ""),
        ("E-17", "Cedar", "prod", "", ""),
        ("E-170b", "Cedar", "prod", "", ""),
        ("E-170 and E-340", "Cedar", "", "", ""),
        ("Что уже пробовали при E-340?", "Cedar", "prod", "", "WiFi"),
        ("E-340", "Violet", "prod", "", ""),
        ("E-340", "", "", "", ""),
        ("F42", "", "home", "Scanner", ""),
        ("F42", "Violet", "", "", ""),
        ("спуллер", "Cedar", "", "", ""),
        ("Сканер пропала сеть", "Cedar", "prod", "", "Сканер"),
        ("spooler stalled", "Cedar", "prod", "Queue Cable", ""),
        ("spooler stalled", "Cedar", "dev", "Driver", ""),
        ("error", "Cedar", "", "", ""),
        ("что помогло", "Cedar", "", "", ""),
        ("Restart", "Cedar", "", "", ""),
    ],
)


SUBJECTS = [
    ("Любимый чай", "сенча", "улун"),
    ("Кофемолка", "Марта", "Искра"),
    ("Цвет двери", "красный", "серый"),
    ("Пункт выдачи", "Север", "Юг"),
    ("Desk", "oak", "pine"),
    ("Bike model", "Rover", "Finch"),
    ("Default printer", "Laser 15", "Jet 22"),
    ("Display cable", "HDMI", "USB-C"),
]


class Corrections(PlanningFixture):
    def replay(self, subject, old, new, mode):
        path = "wiki/old.md"
        self.note(path, "global", "note", subject, subject + " — " + old + ".", created=when(-7))
        fact = self.write("fact", subject, value=old, date=when(-6))
        latest = self.change(fact, value=new)
        if mode == "other":
            self.note("wiki/other.md", "Other", "note", subject, subject + " — " + old + ".")
            other = self.call("recall_context", query=subject, scope="Other")
            self.assertIn("wiki/other.md", str(other["recommended_context"]))
            self.assertNotIn("personal_context", other)
        else:
            r = self.call(mode, query=subject)
            self.assertEqual(r["personal_context"]["items"][0]["value"], new)
            self.assertNotIn(path, str(r))
            self.assertNotIn(old.casefold(), str(r).casefold())
        self.assertIn(old, self.call("read_page", path=path)["content"])
        self.assertEqual(self.read(record_id=fact["record_id"], history=True), [latest, fact])


scenarios(
    Corrections,
    [(*row, mode) for row in SUBJECTS for mode in ("recall_context", "answer_context", "other")],
)
