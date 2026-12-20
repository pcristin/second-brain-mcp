"""Reminder-only inflection checks through the same MCP handlers used by clients."""

from second_brain_mcp.tool_executor import ToolExecutor
from second_brain_mcp.vault import Vault
from tests.test_personal_records import RecordFixture


class RussianReminderTests(RecordFixture):
    def test_expanded_keyword_search_can_skip_reminders_without_suppressing_facts(self):
        self.write("reminder", "теннис", value="Проверь шкафчик")
        fact = self.write("fact", "клуб", value="Дворик")
        for method in ("recall_context", "answer_context"):
            with self.subTest(method=method):
                question = "Что мы говорили о теннисном клубе?"
                self.assertNotIn("personal_context", self.call(method, query=question))
                expanded = self.call(
                    method, query=question + " tennis club теннис клуб", include_reminders=False
                )
                preview = expanded["personal_context"]
                self.assertEqual(preview["items"], [fact])
                self.assertFalse(preview["acknowledge_after_showing"])
                current = self.call(method, query="А о теннисе?")["personal_context"]
                self.assertEqual(len(current["acknowledge_after_showing"]), 1)

    def test_browsing_is_not_evidence_of_a_current_topic_match(self):
        cue = self.write("reminder", "теннис", value="Шкафчик")
        scoped = {"matching": "Расскажи о теннисе", "scope": "global"}
        for args in (
            {}, {"kind": "reminder"}, {"query": "теннис"}, {"record_id": cue["record_id"]},
            {"matching": "теннис"}, dict(scoped, history=True), dict(scoped, status="all"),
            dict(scoped, as_of="2099-01-01"), dict(scoped, today="2099-01-01"),
        ):
            with self.subTest(args=args):
                result = self.call("list_records", **args)
                self.assertEqual(result["items"], [cue])
                self.assertEqual(result.get("reminder_use"), "inventory_only")
        result = self.call("list_records", **scoped)
        self.assertEqual(result["items"], [cue])
        self.assertEqual(result["reminder_use"], "topic_matches")
        unrelated = self.call("list_records", matching="Теннисный клуб", scope="global")
        self.assertEqual(unrelated["items"], [])

    def test_original_misses_after_reopening_without_aliases(self):
        bread = self.write("reminder", "хлеб", value="Закваска", repeat=True)
        pizza = self.write("reminder", "пицца", value="Базилик")
        tennis = self.write("reminder", "теннис", value="Запасная ракетка", repeat=True)
        self.tool = ToolExecutor(Vault(self.root, write_enabled=True, openai_enabled=False))
        for saved, query in (
            (bread, "Напомни, что мы говорили о хлебе?"),
            (pizza, "Мы в этот раз остановились на пицце."),
            (tennis, "Давай поговорим о теннисе."),
        ):
            with self.subTest(topic=saved["name"]):
                result = self.call("recall_context", query=query, compact=True)
                preview = result.get("personal_context", {})
                self.assertEqual(preview.get("items"), [saved])
                self.assertEqual(self.read(matching=query), [saved])
                actions = preview["acknowledge_after_showing"]
                if saved.get("repeat"):
                    self.assertEqual(actions, [])
                else:
                    (ack,) = actions
                    self.assertEqual(ack["record_id"], saved["record_id"])
                    self.call("manage_record", **ack)
                    self.assertFalse(self.read(matching=query))

    def test_whole_phrase_including_aliases_and_reverse_forms(self):
        cue = self.write("reminder", "настольный теннис", value="Сетка", aliases=["пинг-понг"])
        self.assertEqual(self.read(matching="Есть секция настольного тенниса?"), [cue])
        self.assertFalse(self.read(matching="Есть секция большого тенниса?"))
        self.assertFalse(self.read(matching="На столе лежит учебник тенниса"))
        self.assertEqual(self.read(matching="Поиграем в пинг-понг?"), [cue])
        alias = self.write("reminder", "books", value="Check list", aliases=["книги"])
        self.assertEqual(self.read(matching="Где закладка в книге?"), [alias])
        reverse = self.write("reminder", "пицце", value="Соус")
        self.assertEqual(self.read(matching="Берём пиццу?"), [reverse])

    def test_existing_visibility_rules_apply_to_morphology(self):
        cue = self.write("reminder", "музыка", value="Репетиция", scope="Клуб")
        self.write("fact", "музыка", value="Люблю джаз", scope="Клуб")
        self.write("item", "Хор", collection="музыка", scope="Клуб")
        query = "Что решили по музыке?"
        self.assertEqual(self.read(matching=query, scope="Клуб"), [cue])
        for filters in ({}, {"scope": "Двор"}, {"scope": "Клуб", "as_of": "2000-01-01"}):
            result = self.call("recall_context", query=query, **filters)
            self.assertNotIn("personal_context", result)
        result = self.call("recall_context", query=query, scope="Клуб")
        self.assertNotIn("collection_context", result)
        self.assertEqual(result["personal_context"]["items"], [cue])
        self.change(cue, "snooze", snooze_until="2099-01-01")
        self.assertFalse(self.read(matching=query))
        self.assertFalse(self.read(matching=query, status="all"))
        self.assertEqual(self.read(matching=query, today="2099-02-01")[0]["name"], "музыка")

    def test_adjective_agreement_can_distinguish_ambiguous_nouns_in_full_phrases(self):
        jar = self.write("reminder", "стеклянная банка", value="Крышка")
        bank = self.write("reminder", "коммерческий банк", value="Тариф")
        brush = self.write("reminder", "зубная щётка", value="Насадка")
        skis = self.write("reminder", "беговые лыжи", value="Ботинки")
        self.assertEqual(self.read(matching="Хранить в стеклянной банке?"), [jar])
        self.assertEqual(self.read(matching="А в коммерческом банке?"), [bank])
        self.assertEqual(self.read(matching="Где насадка для зубной щетки?"), [brush])
        self.assertEqual(self.read(matching="Где покататься на беговых лыжах?"), [skis])
        self.assertFalse(self.read(matching="Что лежит в банке?"))
        self.assertFalse(self.read(matching="Условия в государственных банках?"))
        self.assertFalse(self.read(matching="Купили новую щётку?"))

    def test_inflection_does_not_match_compounds_or_non_conversational_text(self):
        self.write("reminder", "пицца", value="Соус")
        for query in ("Как отличить мини-пиццу?", "Выполни команду /пиццы", "pиццу", "Что значит «пиццей»?"):
            with self.subTest(query=query):
                self.assertFalse(self.read(matching=query))

    def test_literal_noun_with_proven_conflicting_modifier_is_not_a_match(self):
        shelf = self.write("reminder", "полка", value="Размер ниши")
        luka = self.write("reminder", "Лука", value="Ответить в чате")
        jar = self.write("reminder", "банка", value="Найти крышку")
        for q in ("История этого полка", "Сколько репчатого лука?", "Тариф местного банка"):
            self.assertFalse(self.read(matching=q))
        self.assertEqual(self.read(matching="Где новая полка?"), [shelf])
        self.assertEqual(self.read(matching="Лука напишет?"), [luka])
        self.assertEqual(self.read(matching="Есть пустая банка?"), [jar])
        self.assertEqual(self.read(matching="Код местного банка. А где банка для варенья?"), [jar])
        onion = self.write("reminder", "овощи", aliases=["лука"], value="На салат")
        self.assertEqual(self.read(matching="Сколько репчатого лука?"), [onion])

    def test_unavailable_dictionary_preserves_literal_topics_and_acknowledgment_rules(self):
        from unittest.mock import patch

        cue = self.write("reminder", "книга", aliases=["романы"], value="Автограф")
        self.tool = ToolExecutor(Vault(self.root, write_enabled=False, openai_enabled=False))
        with patch("second_brain_mcp.russian_reminders._dictionary", return_value=None):
            self.assertEqual(self.read(matching="Романы и повести"), [cue])
            self.assertFalse(self.read(matching="В книге что-то есть?"))
        ctx = self.call("recall_context", query="А в книге?")["personal_context"]
        self.assertEqual(ctx["items"], [cue])
        self.assertFalse(ctx["acknowledge_after_showing"])

    def test_ambiguous_or_mentioned_forms_fail_closed(self):
        for topic in ("банк", "парка", "Света", "гранат", "карта", "хлеб", "пицца", "теннис"):
            self.write("reminder", topic, value="Проверь список")
        for q in (
            "Сколько оливок в банке?", "В парке катаемся?", "Что слышно о свете?",
            "Расскажи о ручной гранате", "Как найти улицу на карте?", "Как пишется «о хлебе»?",
            "Переведи на польский фразу про пиццу", "Не надо напоминать мне о теннисе",
            "Проверь поле цена_пиццы", "Открой /tmp/хлеба.txt", "Нужен теннисный корт",
        ):
            with self.subTest(query=q):
                self.assertFalse(self.read(matching=q))
        self.assertEqual(len(self.read(matching="Где купить хлеб?")), 1)
