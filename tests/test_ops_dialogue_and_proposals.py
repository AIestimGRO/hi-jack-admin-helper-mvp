"""R1.3: opt-in, topic-aware brainstorming and confirmed operational tasks."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ops_agent.ai import Finding, OpenAIAnalyzer
from ops_agent.bot import deliver_pending
from ops_agent.core import OperationsAgent, Settings, Store


def group(number, chat, user, text, **extra):
    return {"update_id": number, "message": {
        "message_id": number, "chat": {"id": chat, "type": "supergroup"},
        "from": {"id": user, "is_bot": False}, "text": text, **extra,
    }}


def callback(number, user, chat, message_id, data):
    return {"update_id": number, "callback_query": {
        "from": {"id": user, "is_bot": False}, "data": data,
        "message": {"message_id": message_id,
                    "chat": {"id": chat, "type": "supergroup"}},
    }}


class Analyzer:
    def __init__(self):
        self.turns = []

    def analyze(self, text, *, strategic=False):
        actionable = "проверь" in text.lower() or "подготовь" in text.lower()
        return Finding(actionable, text[:180] if actionable else "", "operations")

    def dialogue_turn(self, *, role, topic, message, context, direct):
        self.turns.append({"role": role, "topic": topic, "message": message,
                           "context": context, "direct": direct})
        if "другой вопрос" in message.lower():
            return {"same_topic": False, "should_reply": False, "topic": "", "reply": ""}
        if "просто читаю" in message.lower():
            return {"same_topic": True, "should_reply": False, "topic": topic, "reply": ""}
        return {"same_topic": True, "should_reply": True,
                "topic": topic or "Как улучшить турниры", "reply": "Есть нюанс: оценим загрузку команды."}


class Telegram:
    def __init__(self):
        self.calls = []

    def call(self, method, payload):
        self.calls.append((method, payload))
        return {"message_id": 700 + len(self.calls)}


class DialogueAndProposalsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.sqlite"

    def make(self, *, dialogue=True, proposals=False, sending=True, approvers=frozenset()):
        settings = Settings(
            owner_user_id=101, operations_chat_ids=frozenset({-1001}),
            strategy_chat_ids=frozenset({-1002}), staff_chat_ids=frozenset({-1003}),
            dealer_chat_ids=frozenset({-1004}), channel_chat_ids=frozenset({-1005}),
            comments_chat_ids=frozenset({-1006}), multichat_enabled=True,
            database_path=self.path, sending_enabled=sending, management_enabled=True,
            dialogue_enabled=dialogue, dialogue_chat_ids=frozenset({-1002, -1001, -1003}),
            task_suggestions_enabled=proposals,
            task_suggestion_chat_ids=frozenset({-1001}) if proposals else frozenset(),
            task_approver_user_ids=approvers, bot_username="HJackAI_bot",
        )
        store = Store(self.path)
        analyzer = Analyzer()
        agent = OperationsAgent(settings, store, analyzer=analyzer, strategy_analyzer=analyzer)
        return settings, store, agent, analyzer

    def test_explicit_name_opens_strategy_and_threaded_response(self):
        settings, store, agent, analyzer = self.make()
        agent.process(group(1, -1002, 202, "Джек, а как повысить посещаемость турниров?"))
        rows = store.pending_outgoing()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["target_chat_id"], -1002)
        self.assertEqual(rows[0]["reply_message_id"], 1)
        self.assertEqual(analyzer.turns[0]["role"], "strategy")
        self.assertTrue(analyzer.turns[0]["direct"])
        telegram = Telegram()
        self.assertEqual(deliver_pending(telegram, settings, store), 1)
        self.assertEqual(telegram.calls[0][1]["reply_parameters"]["message_id"], 1)
        self.assertFalse(telegram.calls[0][1]["reply_parameters"]["allow_sending_without_reply"])

    def test_same_topic_continues_without_repeat_call_and_fade_out(self):
        _, store, agent, analyzer = self.make()
        agent.process(group(1, -1002, 202, "Джек, что с турнирами?"))
        agent.process(group(2, -1002, 303, "А если снизить бай-ин?"))
        self.assertEqual(len(analyzer.turns), 2)
        self.assertFalse(analyzer.turns[1]["direct"])
        self.assertEqual(len(store.pending_outgoing()), 2)
        agent.process(group(3, -1002, 303, "Другой вопрос: ремонт дверей"))
        agent.process(group(4, -1002, 303, "А когда починят дверь?"))
        self.assertEqual(len(analyzer.turns), 3)
        self.assertEqual(len(store.pending_outgoing()), 2)

    def test_model_can_listen_without_intervening(self):
        _, store, agent, _ = self.make()
        agent.process(group(1, -1002, 202, "Джек, brainstorm по маркетингу"))
        agent.process(group(2, -1002, 303, "Просто читаю, обсудим потом"))
        self.assertEqual(len(store.pending_outgoing()), 1)

    def test_replay_does_not_duplicate_dialogue_or_run_model_again(self):
        _, store, agent, analyzer = self.make()
        update = group(1, -1002, 202, "Джек, посмотрим на расписание?")
        agent.process(update)
        agent.process(update)
        self.assertEqual(len(analyzer.turns), 1)
        self.assertEqual(len(store.pending_outgoing()), 1)

    def test_dialogue_sending_disabled_never_calls_model(self):
        _, store, agent, analyzer = self.make(sending=False)
        agent.process(group(1, -1002, 202, "Джек, что по фрироллам?"))
        self.assertEqual(analyzer.turns, [])
        self.assertFalse(store.pending_outgoing())

    def test_exact_mention_or_reply_to_real_bot_starts_topic(self):
        _, store, agent, _ = self.make()
        agent.process(group(1, -1001, 202, "@HJackAI_bot обсудим отчёт?"))
        agent.process(group(2, -1003, 303, "Вопрос тебе", reply_to_message={
            "message_id": 55, "from": {"id": 990, "is_bot": True, "username": "HJackAI_bot"}}))
        self.assertEqual(len(store.pending_outgoing()), 2)

    def test_other_bot_reply_and_name_substring_do_not_trigger(self):
        _, store, agent, analyzer = self.make()
        agent.process(group(1, -1002, 202, "Джекпот сегодня!"))
        agent.process(group(2, -1001, 202, "Вопрос", reply_to_message={
            "message_id": 33, "from": {"id": 777, "is_bot": True, "username": "OtherBot"}}))
        self.assertEqual(analyzer.turns, [])
        self.assertEqual(len(store.pending_outgoing()), 0)

    def test_session_timeout_no_reactivation(self):
        _, store, agent, analyzer = self.make()
        agent.process(group(1, -1002, 202, "Джек, поговорим об акции"))
        store.conn.execute("UPDATE dialogue_sessions SET updated_at='2020-01-01 00:00:00'")
        store.conn.commit()
        agent.process(group(2, -1002, 202, "И ещё акция в пятницу"))
        self.assertEqual(len(analyzer.turns), 1)

    def test_dialogue_caps_hourly_replies(self):
        _, store, agent, analyzer = self.make()
        for number in range(1, 28):
            agent.process(group(number, -1002, 202, "Джек, обсуждаем турниры"))
        self.assertEqual(len(analyzer.turns), 27)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM outgoing WHERE event_key LIKE 'dialogue:%'").fetchone()[0], 24)

    def test_dialogue_caps_model_calls_after_sustained_activity(self):
        _, store, agent, analyzer = self.make()
        for number in range(1, 68):
            agent.process(group(number, -1002, 202, "Джек, обсуждаем турниры"))
        self.assertEqual(len(analyzer.turns), 60)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM dialogue_checks").fetchone()[0], 60)

    def test_chat_isolation_and_no_public_replies(self):
        _, store, agent, analyzer = self.make()
        agent.process(group(1, -1002, 202, "Джек, обсудим закупки"))
        agent.process(group(2, -1001, 303, "Я думаю, лучше заказать заранее"))
        agent.process(group(3, -1006, 404, "Джек, как дела?"))
        self.assertEqual(len(analyzer.turns), 1)
        self.assertTrue(all(row["target_chat_id"] == -1002 for row in store.pending_outgoing()))

    def test_fail_closed_config_and_disabled_flags(self):
        with self.assertRaises(ValueError):
            Settings(owner_user_id=101, operations_chat_ids=frozenset({-1001}),
                     dialogue_enabled=True, dialogue_chat_ids=frozenset({-1006}),
                     comments_chat_ids=frozenset({-1006}), multichat_enabled=True)
        with self.assertRaises(ValueError):
            Settings(owner_user_id=101, operations_chat_ids=frozenset({-1001}),
                     task_suggestions_enabled=True, task_suggestion_chat_ids=frozenset({-1002}))
        with self.assertRaises(ValueError):
            Settings(owner_user_id=101, operations_chat_ids=frozenset({-1001}),
                     strategy_chat_ids=frozenset({-1002}),
                     dialogue_enabled=True, dialogue_chat_ids=frozenset({-1002}))
        with self.assertRaises(ValueError):
            Settings(owner_user_id=101, operations_chat_ids=frozenset({-1001}),
                     multichat_enabled=True, task_suggestions_enabled=True,
                     task_suggestion_chat_ids=frozenset({-1001}), management_enabled=False)
        _, store, agent, analyzer = self.make(dialogue=False)
        agent.process(group(1, -1002, 202, "Джек, а что думаешь?"))
        self.assertEqual(analyzer.turns, [])
        self.assertEqual(len(store.pending_outgoing()), 0)

    def test_explicit_environment_mapping_uses_numeric_group_ids(self):
        with patch.dict(os.environ, {
            "HJOPS_OWNER_USER_ID": "101", "HJOPS_OPERATIONS_CHAT_IDS": "-1001",
            "HJOPS_STRATEGY_CHAT_IDS": "-1002", "HJOPS_STAFF_CHAT_IDS": "-1003",
            "HJOPS_DEALER_CHAT_IDS": "-1004", "HJOPS_MULTICHAT_ENABLED": "true",
            "HJOPS_MANAGEMENT_ENABLED": "true", "HJOPS_DIALOGUE_ENABLED": "true",
            "HJOPS_DIALOGUE_CHAT_IDS": "-1001,-1002", "HJOPS_TASK_SUGGESTIONS_ENABLED": "true",
            "HJOPS_TASK_SUGGESTION_CHAT_IDS": "-1001", "HJOPS_TASK_APPROVER_IDS": "303",
            "HJOPS_EXPECTED_BOT_USERNAME": "HJackAI_bot",
        }, clear=True):
            settings = Settings.from_env()
        self.assertEqual(settings.dialogue_chat_ids, frozenset({-1001, -1002}))
        self.assertEqual(settings.task_suggestion_chat_ids, frozenset({-1001}))
        self.assertEqual(settings.task_approver_user_ids, frozenset({303}))

    def test_concrete_assignment_suggested_in_source_thread(self):
        settings, store, agent, _ = self.make(dialogue=False, proposals=True)
        agent.process(group(1, -1001, 202, "Артём, проверь остатки воды к пятнице"))
        rows = store.pending_outgoing()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reply_message_id"], 1)
        self.assertIn("Зафиксировать", rows[0]["text"])
        markup = json.loads(rows[0]["reply_markup_json"])
        callbacks = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]
        self.assertIn("hj:task:artem:1", callbacks)
        self.assertIn("hj:task:ilya:1", callbacks)
        self.assertEqual(store.get_item(1)["status"], "pending")
        telegram = Telegram()
        self.assertEqual(deliver_pending(telegram, settings, store), 1)
        self.assertFalse(telegram.calls[0][1]["reply_parameters"]["allow_sending_without_reply"])

    def test_assignment_can_be_detected_without_imperative_check_word(self):
        class AssignedAnalyzer(Analyzer):
            def analyze(self, text, *, strategic=False):
                return Finding(True, "Разобраться с доставкой воды", "operations")

        settings, store, _, _ = self.make(dialogue=False, proposals=True)
        agent = OperationsAgent(settings, store, analyzer=AssignedAnalyzer())
        agent.process(group(1, -1001, 202, "Илья, возьми вопрос доставки воды на себя"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM task_proposals").fetchone()[0], 1)

    def test_assignment_prompt_does_not_duplicate_active_dialogue_reply(self):
        _, store, agent, analyzer = self.make(dialogue=True, proposals=True)
        agent.process(group(1, -1001, 202, "Джек, обсудим смены?"))
        agent.process(group(2, -1001, 303, "Артём, проверь остатки воды"))
        event_keys = [row[0] for row in store.conn.execute("SELECT event_key FROM outgoing ORDER BY id")]
        self.assertEqual(len([k for k in event_keys if k.startswith("dialogue:")]), 1)
        self.assertEqual(len([k for k in event_keys if k.startswith("task-proposal:")]), 1)
        self.assertEqual(len(analyzer.turns), 1)

    def test_unauthorized_wrong_chat_and_forged_callback_rejected(self):
        settings, store, agent, _ = self.make(dialogue=False, proposals=True, approvers=frozenset({303}))
        agent.process(group(1, -1001, 202, "Илья, подготовь инвентарь"))
        telegram = Telegram()
        deliver_pending(telegram, settings, store)
        agent.process(callback(2, 909, -1001, 701, "hj:task:ilya:1"))
        agent.process(callback(3, 303, -1002, 701, "hj:task:ilya:1"))
        agent.process(callback(4, 303, -1001, 999, "hj:task:ilya:1"))
        self.assertEqual(store.get_item(1)["status"], "pending")
        agent.process(callback(5, 303, -1001, 701, "hj:task:ilya:1"))
        self.assertEqual(store.get_item(1)["status"], "approved")
        self.assertEqual(store.conn.execute("SELECT assignee FROM task_details WHERE item_id=1").fetchone()[0], "Илья")
        agent.process(callback(6, 303, -1001, 701, "hj:task:artem:1"))
        self.assertEqual(store.conn.execute("SELECT assignee FROM task_details WHERE item_id=1").fetchone()[0], "Илья")

    def test_owner_can_reject_without_approving(self):
        settings, store, agent, _ = self.make(dialogue=False, proposals=True)
        agent.process(group(1, -1001, 202, "Артём, проверь воду"))
        deliver_pending(Telegram(), settings, store)
        agent.process(callback(2, 101, -1001, 701, "hj:task:dismiss:1"))
        self.assertEqual(store.get_item(1)["status"], "rejected")

    def test_proposal_replay_does_not_duplicate_work_or_suggestions(self):
        _, store, agent, _ = self.make(dialogue=False, proposals=True)
        update = group(1, -1001, 202, "Артём, проверь воду")
        agent.process(update)
        agent.process(update)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM task_proposals").fetchone()[0], 1)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0], 1)

    def test_strategy_history_never_enters_ops_dialogue_prompt(self):
        class FakeResponses:
            def __init__(self):
                self.calls = []

            def create(self, **kwargs):
                self.calls.append(kwargs)
                return type("Response", (), {"output_text": json.dumps({
                    "same_topic": True, "should_reply": True,
                    "topic": "Тема", "reply": "Сравним варианты",
                })})()

        model = OpenAIAnalyzer.__new__(OpenAIAnalyzer)
        model.client = type("Client", (), {"responses": FakeResponses()})()
        model.model = "test"
        model.context = "Общее правило"
        model.leadership_context = "СЕКРЕТ ИЗ EXPRESS"
        model.dialogue_turn(role="operations", topic="", message="Джек, привет",
                            context="Ислам обсуждает воду", direct=True)
        ops = model.client.responses.calls[-1]
        self.assertNotIn("СЕКРЕТ ИЗ EXPRESS", ops["input"])
        self.assertFalse(ops["store"])
        self.assertEqual(ops["text"]["format"]["type"], "json_schema")
        model.dialogue_turn(role="strategy", topic="", message="Джек, привет",
                            context="Ислам обсуждает план", direct=True)
        self.assertIn("СЕКРЕТ ИЗ EXPRESS", model.client.responses.calls[-1]["input"])

    def test_dialogue_reads_only_approved_current_rules(self):
        class PolicyModel(Analyzer):
            def __init__(self):
                super().__init__()
                self.policy = ""

            def set_context(self, text):
                self.policy = text

        settings, store, _, _ = self.make()
        with store.conn:
            store.conn.execute("INSERT INTO knowledge(key,value,approved_by) VALUES(?,?,?)",
                               ("water", "Остатки воды проверяет Артём", 101))
        model = PolicyModel()
        agent = OperationsAgent(settings, store, analyzer=Analyzer(), strategy_analyzer=Analyzer(),
                                dialogue_analyzer=model)
        agent.process(group(1, -1002, 202, "Джек, что с водой?"))
        self.assertIn("Остатки воды проверяет Артём", model.policy)

    def test_existing_task_classifier_receives_rules_before_classifying(self):
        class CapturePolicy(Analyzer):
            def __init__(self):
                super().__init__()
                self.policy = ""
                self.during_analysis = ""

            def set_context(self, text):
                self.policy = text

            def analyze(self, text, *, strategic=False):
                self.during_analysis = self.policy
                return super().analyze(text, strategic=strategic)

        settings, store, _, _ = self.make(dialogue=False)
        with store.conn:
            store.conn.execute("INSERT INTO knowledge(key,value,approved_by) VALUES(?,?,?)",
                               ("water", "Остатки воды проверяет Артём", 101))
        model = CapturePolicy()
        agent = OperationsAgent(settings, store, analyzer=model)
        agent.process(group(1, -1001, 202, "Нужно проверить ситуацию"))
        self.assertIn("Остатки воды проверяет Артём", model.during_analysis)

    def test_proposals_never_in_strategy_or_all_staff_and_not_on_banter(self):
        _, store, agent, _ = self.make(dialogue=False, proposals=True)
        agent.process(group(1, -1002, 202, "Илья, подготовь план"))
        agent.process(group(2, -1003, 202, "Артём, проверь смены"))
        agent.process(group(3, -1001, 202, "Просто разговор об идеях"))
        self.assertFalse(any(row["event_key"].startswith("task-proposal:")
                             for row in store.pending_outgoing()))

    def test_delivery_does_not_whitelist_any_arbitrary_strategy_message(self):
        settings, store, _, _ = self.make()
        store.queue("unsafe:1", -1002, "Неавторизованное сообщение")
        with self.assertRaises(RuntimeError):
            deliver_pending(Telegram(), settings, store)


if __name__ == "__main__":
    unittest.main()
