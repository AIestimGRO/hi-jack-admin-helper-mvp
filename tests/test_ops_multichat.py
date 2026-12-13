"""R1.3: six allowlisted Telegram sources, audience triage and owner memory."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from ops_agent.ai import Finding, OpenAIAnalyzer
from ops_agent.bot import deliver_pending, poll_once
from ops_agent.core import OperationsAgent, Settings, Store


def group(number: int, chat: int, user: int, text: str, **fields: object) -> dict:
    return {"update_id": number, "message": {
        "message_id": number, "chat": {"id": chat, "type": "supergroup"},
        "from": {"id": user, "is_bot": False}, "text": text, **fields,
    }}


def owner(number: int, text: str, **fields: object) -> dict:
    return {"update_id": number, "message": {
        "message_id": number, "chat": {"id": 101, "type": "private"},
        "from": {"id": 101, "is_bot": False}, "text": text, **fields,
    }}


def channel(number: int, chat: int, *, text: str = "", caption: str = "",
            edited: bool = False) -> dict:
    return {"update_id": number, "edited_channel_post" if edited else "channel_post": {
        "message_id": 55, "chat": {"id": chat, "type": "channel"},
        **({"text": text} if text else {}),
        **({"caption": caption, "photo": [{"file_id": "safe-id"}]} if caption else {}),
    }}


class Analyzer:
    def analyze(self, text: str, *, strategic: bool = False) -> Finding:
        return Finding("нужно" in text.lower(), "Проверить поставку", "operations", "normal")

    def analyze_audience(self, text: str) -> dict:
        if "рейтинг" in text.lower():
            return {"kind": "complaint", "summary": "Не начислен рейтинг", "priority": "high"}
        if "?" in text:
            return {"kind": "question", "summary": "Вопрос о турнире", "priority": "normal"}
        if "предлагаю" in text.lower():
            return {"kind": "suggestion", "summary": "Пожелание игрока", "priority": "normal"}
        return {"kind": "other", "summary": "", "priority": "normal"}

    def suggest_rules(self, observations: list[dict]) -> list[dict]:
        first_id = observations[0]["id"]
        return [{"key": "bar_supplies", "value": "Артём проверяет остатки перед турниром",
                 "evidence_ids": [first_id]}]

    def draft_channel_post(self, brief: str, examples: list[str], rules: str) -> str:
        return "♠️ Hi, Jack Club — " + brief + "\nУточните детали в расписании."


class Telegram:
    def __init__(self, events=None):
        self.events = events or []
        self.calls = []

    def call(self, method, payload):
        self.calls.append((method, payload))
        if method == "getUpdates":
            return self.events
        return {"message_id": len(self.calls)}


class MultichatTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "ops.sqlite"

    def make(self, *, enabled=True, sending=True, analyzer=None, strategy_analyzer=None,
             channel_ids=frozenset({-1005}), channel_profile_path=None,
             leadership_profile_path=None, dialogue_enabled=False,
             dialogue_chat_ids=frozenset(), dialogue_analyzer=None):
        settings = Settings(
            owner_user_id=101,
            operations_chat_ids=frozenset({-1001}),
            strategy_chat_ids=frozenset({-1002}),
            dealer_chat_ids=frozenset({-1003}),
            staff_chat_ids=frozenset({-1004}),
            channel_chat_ids=channel_ids,
            comments_chat_ids=frozenset({-1006}),
            multichat_enabled=enabled,
            database_path=self.path, sending_enabled=sending, management_enabled=True,
            writing_enabled=True, channel_profile_path=channel_profile_path,
            leadership_profile_path=leadership_profile_path,
            dialogue_enabled=dialogue_enabled, dialogue_chat_ids=dialogue_chat_ids,
        )
        store = Store(self.path)
        agent = OperationsAgent(settings, store, analyzer=analyzer or Analyzer(),
                                strategy_analyzer=strategy_analyzer,
                                dialogue_analyzer=dialogue_analyzer)
        return settings, store, agent

    def test_six_roles_require_opt_in_and_disjoint_ids(self):
        settings, store, agent = self.make(enabled=False)
        self.assertEqual(settings.source_role(-1001, "supergroup"), "operations")
        self.assertIsNone(settings.source_role(-1004, "supergroup"))
        agent.process(group(1, -1004, 201, "нужно назначить дилера"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 0)
        settings_on, _, _ = self.make(enabled=True)
        self.assertEqual([settings_on.source_role(-1000-i, "channel" if i == 5 else "supergroup")
                          for i in range(1, 7)],
                         ["operations", "strategy", "dealer", "staff", "channel", "comments"])
        self.assertIsNone(settings_on.source_role(-1005, "supergroup"))
        with self.assertRaises(ValueError):
            Settings(owner_user_id=101, operations_chat_ids=frozenset({-1}),
                     staff_chat_ids=frozenset({-1}), multichat_enabled=True)

    def test_owner_only_chatid_in_unknown_group(self):
        settings, store, agent = self.make()
        agent.process(group(1, -123456, 201, "/chatid@HJackAI_bot"))
        agent.process(group(2, -123456, 101, "/chatid@HJackAI_bot"))
        output = store.pending_outgoing()
        self.assertEqual(len(output), 1)
        self.assertEqual(output[0]["target_chat_id"], 101)
        self.assertIn("-123456", output[0]["text"])
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 0)
        telegram = Telegram()
        deliver_pending(telegram, settings, store)
        self.assertEqual(telegram.calls[0][1]["chat_id"], 101)

    def test_channel_forward_discovery_only_owner(self):
        _, store, agent = self.make()
        forwarded = owner(1, "", forward_origin={"type": "channel",
                          "chat": {"id": -100555, "type": "channel"}, "message_id": 10})
        agent.process(forwarded)
        self.assertIn("-100555", store.pending_outgoing()[0]["text"])
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 0)

    def test_long_poll_subscribes_to_new_and_edited_channel_posts(self):
        settings, store, agent = self.make()
        telegram = Telegram([channel(1, -1005, text="Встреча в 19:00")])
        self.assertEqual(poll_once(telegram, settings, store, agent), 1)
        accepted = telegram.calls[0][1]["allowed_updates"]
        self.assertIn("channel_post", accepted)
        self.assertIn("edited_channel_post", accepted)
        self.assertIn("edited_message", accepted)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 1)

    def test_records_all_six_sources_and_skips_unknown(self):
        _, store, agent = self.make()
        for i, chat_id in enumerate((-1001, -1002, -1003, -1004, -1006), 1):
            agent.process(group(i, chat_id, 200+i, "Обычное сообщение " + str(i)))
        agent.process(channel(6, -1005, caption="Турнир в субботу в 19:00"))
        agent.process(group(7, -1999, 300, "Секретная переписка"))
        rows = store.conn.execute("SELECT role,body FROM observations ORDER BY id").fetchall()
        self.assertEqual([row["role"] for row in rows],
                         ["operations", "strategy", "dealer", "staff", "comments", "channel"])
        self.assertEqual(rows[-1]["body"], "Турнир в субботу в 19:00")
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0], 0)

    def test_observations_redact_tokens_before_storage_and_model_review(self):
        class CaptureAnalyzer(Analyzer):
            def __init__(self):
                self.last_audience_input = ""

            def analyze_audience(self, text):
                self.last_audience_input = text
                return {"kind": "other", "summary": "", "priority": "normal"}

        analyzer = CaptureAnalyzer()
        _, store, agent = self.make(analyzer=analyzer)
        token = "sk-proj-test-secret-1234567890123456789"
        agent.process(group(1, -1006, 202, "Вопрос по турниру? token=" + token))
        body = store.conn.execute("SELECT body FROM observations").fetchone()[0]
        self.assertNotIn(token, body)
        self.assertNotIn(token, analyzer.last_audience_input)

    def test_edits_and_replayed_updates_update_in_place(self):
        _, store, agent = self.make()
        first = channel(1, -1005, text="Встреча в 19:00")
        agent.process(first)
        agent.process(first)
        agent.process(channel(2, -1005, text="Встреча в 18:00", edited=True))
        row = store.conn.execute("SELECT body,edit_count FROM observations").fetchone()
        self.assertEqual((row["body"], row["edit_count"]), ("Встреча в 18:00", 1))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 1)

    def test_edited_comment_no_longer_reports_a_retracted_complaint(self):
        _, store, agent = self.make()
        original = group(1, -1006, 202, "Мне не начислили рейтинг!")
        agent.process(original)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM audience_signals").fetchone()[0], 1)
        edited = group(2, -1006, 202, "Спасибо, всё начислили")
        edited["edited_message"] = edited.pop("message")
        edited["edited_message"]["message_id"] = 1
        agent.process(edited)
        self.assertEqual(store.conn.execute("SELECT body FROM observations").fetchone()[0],
                         "Спасибо, всё начислили")
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM audience_signals").fetchone()[0], 0)

    def test_discussion_mirror_links_to_channel_without_case_or_duplicate_task(self):
        _, store, agent = self.make()
        agent.process(channel(1, -1005, text="Нужно проверить расписание"))
        mirror = group(2, -1006, 201, "Нужно проверить расписание",
                       is_automatic_forward=True,
                       forward_origin={"type": "channel", "chat": {"id": -1005},
                                       "message_id": 55})
        agent.process(mirror)
        agent.process(group(3, -1006, 222, "Почему рейтинг не начислен?",
                            message_thread_id=2))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0], 0)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM audience_signals").fetchone()[0], 1)
        row = store.conn.execute("SELECT role,origin_chat_id,origin_message_id FROM observations "
                                 "WHERE chat_id=-1006 AND message_id=2").fetchone()
        self.assertEqual((row["role"], row["origin_chat_id"], row["origin_message_id"]),
                         ("comments", -1005, 55))
        self.assertIn("-1006", agent.multichat.feedback())

    def test_discussion_mirror_without_from_is_ingested_as_channel_forward(self):
        _, store, agent = self.make()
        mirror = group(1, -1006, 201, "Турнир в субботу", is_automatic_forward=True,
                       sender_chat={"id": -1005, "type": "channel"},
                       forward_origin={"type": "channel", "chat": {"id": -1005},
                                       "message_id": 55})
        mirror["message"].pop("from")
        agent.process(mirror)
        row = store.conn.execute("SELECT origin_chat_id FROM observations").fetchone()
        self.assertEqual(row[0], -1005)

    def test_multichat_preserves_existing_shift_command_and_staff_report(self):
        _, store, agent = self.make()
        agent.process(group(1, -1001, 202, "Артём, нужно проверить воду"))
        agent.process(group(2, -1001, 202, "/report 1 Вода проверена"))
        agent.process(group(3, -1001, 203, "/shift open Бар и столы готовы"))
        self.assertEqual(store.conn.execute("SELECT report FROM task_details WHERE item_id=1")
                         .fetchone()[0], "Вода проверена")
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM shift_reports").fetchone()[0], 1)

    def test_multichat_replayed_owner_message_does_not_repeat_owner_action(self):
        _, store, agent = self.make()
        first = owner(1, "/style_add Артём, привет! Пожалуйста, проверь сегодня остатки бара "
                         "и сообщи мне, что именно нужно заказать завтра.")
        agent.process(first)
        agent.process(first)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM processed_updates").fetchone()[0], 1)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM writing_samples").fetchone()[0], 1)

    def test_comments_generate_private_owner_case_and_draft_never_public(self):
        settings, store, agent = self.make()
        agent.process(group(1, -1006, 202, "Мне не начислили рейтинг за вчера!"))
        agent.process(owner(2, "/signals"))
        agent.process(owner(3, "/replydraft 1"))
        agent.process(group(4, -1006, 202, "/replydraft 1"))
        outputs = list(store.pending_outgoing())
        self.assertTrue(outputs)
        self.assertTrue(all(x["target_chat_id"] == 101 for x in outputs))
        self.assertIn("провер", outputs[-1]["text"].lower())
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM audience_signals").fetchone()[0], 1)
        deliver_pending(Telegram(), settings, store)

    def test_owner_menu_has_source_feedback_and_learning_buttons(self):
        _, store, agent = self.make()
        agent.process(owner(1, "/start"))
        import json
        menu = json.loads(store.conn.execute(
            "SELECT reply_markup_json FROM outgoing WHERE event_key='owner-response:1'"
        ).fetchone()[0])
        labels = {button["text"] for row in menu["keyboard"] for button in row}
        self.assertTrue({"🌐 Источники", "💬 Игроки", "🧠 Обучение", "📰 Анонсы"} <= labels)
        agent.process(owner(2, "💬 Игроки"))
        result = store.conn.execute(
            "SELECT text FROM outgoing WHERE event_key='owner-response:2'"
        ).fetchone()[0]
        self.assertIn("обратная связь", result.lower())

    def test_owner_generates_unsent_channel_draft_from_examples(self):
        _, store, agent = self.make()
        agent.process(channel(1, -1005, text="♠️ Сегодня Freezeout Light, старт в 19:10!"))
        agent.process(owner(2, "/postdraft Анонс субботнего турнира без выдуманного времени"))
        output = store.conn.execute("SELECT target_chat_id,text FROM outgoing "
                                    "WHERE event_key='owner-response:2'").fetchone()
        self.assertEqual(output["target_chat_id"], 101)
        self.assertIn("НЕ опубликован", output["text"])
        self.assertIn("Анонс субботнего турнира", output["text"])
        self.assertFalse(any(row["target_chat_id"] == -1005 for row in store.pending_outgoing()))

    def test_owner_drafts_from_offline_style_without_channel_subscription(self):
        class CaptureWriter(Analyzer):
            def __init__(self):
                self.received = None

            def draft_channel_post(self, brief, examples, rules):
                self.received = (brief, examples, rules)
                return "♠️ Анонс в фирменном стиле"

        style_path = Path(self.temp.name) / "channel-profile.json"
        style_path.write_text(json.dumps({
            "style": "Тёплая ирония, короткие строки, фирменные символы",
            "examples": ["♠️ Сегодня играем!", "🏁 Спасибо участникам!"],
        }, ensure_ascii=False), encoding="utf-8")
        os.chmod(style_path, 0o600)
        writer = CaptureWriter()
        settings, store, agent = self.make(analyzer=writer, channel_ids=frozenset(),
                                            channel_profile_path=style_path)
        self.assertIsNone(settings.source_role(-1005, "channel"))
        agent.process(owner(10, "/postdraft Анонс турнира с согласованным временем"))
        self.assertEqual(writer.received[1], ["♠️ Сегодня играем!", "🏁 Спасибо участникам!"])
        self.assertIn("Тёплая ирония", writer.received[2])
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 0)
        self.assertTrue(all(x["target_chat_id"] == 101 for x in store.pending_outgoing()))

    def test_draft_fails_honestly_without_style_or_channel_observations(self):
        _, store, agent = self.make(channel_ids=frozenset(),
                                    channel_profile_path=Path(self.temp.name) / "missing.json")
        agent.process(owner(11, "/postdraft Анонс субботнего турнира"))
        text = store.pending_outgoing()[0]["text"]
        self.assertIn("стиля", text)
        self.assertNotIn("Черновик поста", text)

    def test_leadership_profile_is_only_passed_to_strategy_analyzer(self):
        class CaptureStrategy(Analyzer):
            def __init__(self):
                self.private_context = None

            def set_leadership_context(self, text):
                self.private_context = text

        private_file = Path(self.temp.name) / "leadership.json"
        private_file.write_text(json.dumps({
            "context": "Исторический контекст Express: обсуждения не являются решениями",
        }, ensure_ascii=False), encoding="utf-8")
        os.chmod(private_file, 0o600)
        strategy = CaptureStrategy()
        _, store, agent = self.make(leadership_profile_path=private_file,
                                    strategy_analyzer=strategy)
        self.assertIn("обсуждения не являются решениями", strategy.private_context)
        agent.process(group(3, -1002, 202, "Кажется стоит подумать о турнире"))
        self.assertNotIn("Исторический контекст Express", str([dict(row) for row in
            store.conn.execute("SELECT text FROM outgoing").fetchall()]))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 1)

    def test_owner_channel_draft_button_asks_for_plain_text_brief(self):
        _, store, agent = self.make()
        agent.process(channel(9, -1005, text="♠️ Анонс прошлого турнира"))
        agent.process(owner(1, "📰 Анонсы"))
        agent.process(owner(2, "Напиши пост о сегодняшнем турнире, без выдуманных условий"))
        output = store.conn.execute("SELECT text FROM outgoing "
                                    "WHERE event_key='owner-response:2'").fetchone()[0]
        self.assertIn("НЕ опубликован", output)

    def test_learning_requires_owner_approval_with_real_evidence(self):
        _, store, agent = self.make()
        agent.process(group(1, -1001, 202, "Артём, нужно проверить остатки воды"))
        agent.process(owner(2, "/learn"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0], 0)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge_candidates").fetchone()[0], 1)
        agent.process(group(3, -1004, 202, "/learn_approve 1"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0], 0)
        agent.process(owner(4, "/learn_approve 1"))
        self.assertEqual(store.conn.execute("SELECT value FROM knowledge WHERE key='bar_supplies'").fetchone()[0],
                         "Артём проверяет остатки перед турниром")
        agent.process(owner(5, "/learn_approve 1"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0], 1)

    def _learning_card(self, store, candidate=1):
        row = store.conn.execute(
            "SELECT id,reply_markup_json FROM outgoing WHERE event_key LIKE ? ORDER BY id DESC LIMIT 1",
            (f"knowledge-card:%:{candidate}",),
        ).fetchone()
        self.assertIsNotNone(row)
        store.conn.execute("UPDATE outgoing SET sent_message_id=? WHERE id=?", (901, row["id"]))
        return json.loads(row["reply_markup_json"])

    def _learning_click(self, agent, update, data, message_id=901, actor=101, chat=101):
        agent.process({"update_id": update, "callback_query": {
            "id": str(update), "from": {"id": actor, "is_bot": False},
            "message": {"message_id": message_id, "chat": {"id": chat, "type": "private"}},
            "data": data,
        }})

    def test_learning_inbox_cards_and_callback_authorization(self):
        _, store, agent = self.make()
        agent.process(group(1, -1001, 202, "Артём, нужно проверить остатки воды"))
        agent.process(owner(2, "/learn"))
        markup = self._learning_card(store)
        self.assertEqual(len(markup["inline_keyboard"]), 2)
        agent.process(owner(3, "/learn"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge_candidates").fetchone()[0], 1)
        self._learning_click(agent, 4, "kl8:1:approve", actor=202)
        self._learning_click(agent, 5, "kl8:1:approve", chat=-1001)
        self._learning_click(agent, 6, "kl8:1:approve", message_id=999)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0], 0)
        self._learning_click(agent, 7, "kl8:1:approve")
        self._learning_click(agent, 7, "kl8:1:approve")
        self._learning_click(agent, 8, "kl8:1:reject")
        self.assertEqual(store.conn.execute("SELECT status FROM knowledge_candidates").fetchone()[0], "approved")
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0], 1)

    def test_learning_natural_language_requires_bound_or_explicit_candidate(self):
        from unittest.mock import patch
        from ops_agent.knowledge_review import _parse
        self.assertIsNone(_parse("утверди 8", None))
        self.assertIsNone(_parse("утверждаю", None))
        self.assertEqual(_parse("Джек, восьмое наблюдение утверждаю", None), ("approve", 8))
        self.assertEqual(_parse("отклони наблюдение №9", None), ("reject", 9))
        self.assertEqual(_parse("утверждаю, но оплата другая", 8), ("edit", 8))
        self.assertEqual(_parse("утверди наблюдение №9", 8), ("ambiguous", 0))
        _, store, agent = self.make()
        agent.process(group(1, -1001, 202, "Артём, нужно проверить остатки воды"))
        agent.process(owner(2, "/learn"))
        self._learning_card(store)
        with patch.dict(os.environ, {"HJOPS_OWNER_CONTROL_ENABLED": "true"}):
            agent.process(owner(3, "утверждаю", reply_to_message={"message_id": 901}))
        self.assertEqual(store.conn.execute("SELECT status FROM knowledge_candidates").fetchone()[0], "approved")

    def test_learning_corrected_text_requires_preview_and_explicit_confirmation(self):
        from unittest.mock import patch
        _, store, agent = self.make()
        agent.process(group(1, -1001, 202, "Артём, нужно проверить остатки воды"))
        agent.process(owner(2, "/learn"))
        self._learning_card(store)
        self._learning_click(agent, 3, "kl8:1:edit")
        store.conn.execute("UPDATE outgoing SET sent_message_id=902 WHERE event_key='knowledge-edit:1:3'")
        corrected = "Дежурный сотрудник проверяет запасы воды перед открытием клуба."
        with patch.dict(os.environ, {"HJOPS_OWNER_CONTROL_ENABLED": "true"}):
            agent.process(owner(4, corrected, reply_to_message={"message_id": 902}))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0], 0)
        store.conn.execute("UPDATE outgoing SET sent_message_id=903 WHERE event_key='knowledge-preview:1:4'")
        self._learning_click(agent, 5, "kl8:1:apply:4", message_id=903, actor=202)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0], 0)
        self._learning_click(agent, 6, "kl8:1:apply:4", message_id=903)
        self.assertEqual(store.conn.execute("SELECT value FROM knowledge").fetchone()[0], corrected)
        self.assertEqual(store.conn.execute("SELECT value FROM knowledge_candidate_corrections").fetchone()[0], corrected)
        self.assertEqual(store.conn.execute("SELECT value FROM knowledge_candidates").fetchone()[0],
                         "Артём проверяет остатки перед турниром")

    def test_learning_source_is_private_and_stale_evidence_prevents_approval(self):
        from unittest.mock import patch
        with patch.dict(os.environ, {"HJOPS_FOUNDATION_ENABLED": "true"}):
            _, store, agent = self.make()
            agent.process(group(1, -1001, 202, "Артём, нужно проверить остатки воды"))
            agent.process(owner(2, "/learn"))
            self._learning_card(store)
            self._learning_click(agent, 3, "kl8:1:source")
            answer = store.conn.execute(
                "SELECT target_chat_id,text FROM outgoing WHERE event_key='knowledge-response:3'"
            ).fetchone()
            self.assertEqual(answer[0], 101)
            self.assertIn("нужно проверить остатки воды", answer[1])
            store.conn.execute("UPDATE observations SET body='Изменённый источник'")
            self._learning_click(agent, 4, "kl8:1:approve")
            self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0], 0)
            self.assertEqual(store.conn.execute("SELECT status FROM knowledge_candidates").fetchone()[0], "pending")

    def test_hallucinated_evidence_is_rejected(self):
        class BadAnalyzer(Analyzer):
            def suggest_rules(self, observations):
                return [{"key": "fake", "value": "Новая зарплата 100000 рублей",
                         "evidence_ids": [123456]}]

        _, store, agent = self.make(analyzer=BadAnalyzer())
        agent.process(group(1, -1004, 202, "Обычная смена"))
        agent.process(owner(2, "/learn"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge_candidates").fetchone()[0], 0)

    def test_secret_bearing_model_proposal_is_discarded(self):
        class BadAnalyzer(Analyzer):
            def suggest_rules(self, observations):
                return [{"key": "bad_key", "value": "Пароль: sk-proj-123456789012345678901",
                         "evidence_ids": [observations[0]["id"]]}]

        _, store, agent = self.make(analyzer=BadAnalyzer())
        agent.process(group(1, -1004, 202, "Завтра обычная смена"))
        agent.process(owner(2, "/learn"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge_candidates").fetchone()[0], 0)

    def test_learning_without_gpt_does_not_invent_policy(self):
        class BasicAnalyzer:
            def analyze(self, text, *, strategic=False):
                return Finding(False, "")

        _, store, agent = self.make(analyzer=BasicAnalyzer())
        agent.process(group(1, -1003, 202, "Выходим завтра в 19"))
        agent.process(owner(2, "/learn"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge_candidates").fetchone()[0], 0)
        self.assertIn("GPT", store.pending_outgoing()[0]["text"])

    def test_public_comment_cannot_be_promoted_to_internal_rule(self):
        _, store, agent = self.make()
        agent.process(group(1, -1006, 202, "Предлагаю сделать бесплатный вход всем"))
        agent.process(owner(2, "/learn"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge_candidates").fetchone()[0], 0)

    def test_daily_owner_brief_is_idempotent_and_never_sent_to_groups(self):
        _, store, agent = self.make()
        agent.process(group(1, -1003, 202, "Смена согласована"))
        now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(agent.multichat.daily_tick(now), 1)
        self.assertEqual(agent.multichat.daily_tick(now), 0)
        self.assertTrue(all(row["target_chat_id"] == 101 for row in store.pending_outgoing()))

    def test_daily_proposes_knowledge_once_without_approving(self):
        _, store, agent = self.make()
        agent.process(group(1, -1001, 202, "Артём, нужно проверить воду перед турниром"))
        now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(agent.multichat.daily_tick(now, agent.analyzer), 1)
        self.assertEqual(agent.multichat.daily_tick(now, agent.analyzer), 0)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge_candidates").fetchone()[0], 1)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0], 0)

    def test_daily_prunes_expired_raw_observations(self):
        _, store, agent = self.make()
        agent.process(group(1, -1003, 202, "Старое сообщение"))
        store.conn.execute("UPDATE observations SET first_seen='2024-01-01 00:00:00'")
        agent.multichat.daily_tick(datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 0)

    def test_old_schema_migrates_without_touching_tasks_or_knowledge(self):
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TABLE processed_updates(update_id INTEGER PRIMARY KEY,processed_at TEXT)")
        conn.execute("INSERT INTO processed_updates VALUES(100,'2026-01-01')")
        conn.commit()
        conn.close()
        _, store, agent = self.make()
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM processed_updates").fetchone()[0], 1)
        agent.process(group(101, -1001, 202, "Смена открыта"))
        self.assertEqual(store.conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_openai_classifies_public_questions_without_actions_or_storage(self):
        class FakeResponses:
            def create(self, **kwargs):
                self.kwargs = kwargs
                return type("Response", (), {"output_text":
                    '{"kind":"complaint","summary":"Не начислен рейтинг", "priority":"high"}'})()

        responses = FakeResponses()
        analyzer = OpenAIAnalyzer.__new__(OpenAIAnalyzer)
        analyzer.client = type("Client", (), {"responses": responses})()
        analyzer.model = "test-model"
        result = analyzer.analyze_audience("Почему рейтинг не начислен?")
        self.assertEqual(result["kind"], "complaint")
        self.assertIs(responses.kwargs["store"], False)
        self.assertNotIn("tools", responses.kwargs)

    def test_role_aware_ai_distinguishes_dealers_from_full_team(self):
        class FakeResponses:
            def create(self, **kwargs):
                self.kwargs = kwargs
                return type("Response", (), {"output_text":
                    '{"actionable":false,"summary":"","kind":"general",'
                    '"priority":"normal","clarification_question":"",'
                    '"assignee":"","due_at_msk":""}'})()

        responses = FakeResponses()
        analyzer = OpenAIAnalyzer.__new__(OpenAIAnalyzer)
        analyzer.client = type("Client", (), {"responses": responses})()
        analyzer.model = "test-model"
        analyzer.set_source_role("dealer")
        analyzer.analyze("Кто завтра выходит?", strategic=False)
        self.assertIn("дилерский", responses.kwargs["input"].lower())
        analyzer.set_source_role("staff")
        analyzer.analyze("Кто завтра выходит?", strategic=False)
        self.assertIn("общий рабочий", responses.kwargs["input"].lower())

    def test_private_leadership_context_only_for_strategic_ai_requests(self):
        class FakeResponses:
            def create(self, **kwargs):
                self.kwargs = kwargs
                return type("Response", (), {"output_text":
                    '{"actionable":false,"summary":"","kind":"general",'
                    '"priority":"normal","clarification_question":"",'
                    '"assignee":"","due_at_msk":""}'})()

        fake = FakeResponses()
        analyzer = OpenAIAnalyzer.__new__(OpenAIAnalyzer)
        analyzer.client = type("Client", (), {"responses": fake})()
        analyzer.model = "test-model"
        analyzer.set_leadership_context("Частная заметка: никаких автоматических решений")
        analyzer.analyze("Обсуждаем кандидата", strategic=True)
        self.assertIn("никаких автоматических решений", fake.kwargs["input"])
        analyzer.analyze("Вода закончилась", strategic=False)
        self.assertNotIn("Частная заметка", fake.kwargs["input"])

    def test_openai_learning_proposes_evidenced_rules_without_actions(self):
        class FakeResponses:
            def create(self, **kwargs):
                self.kwargs = kwargs
                return type("Response", (), {"output_text":
                    '{"proposals":[{"key":"opening","value":"Открытие клуба в 14:00",'
                    '"evidence_ids":[1]}]}'})()

        responses = FakeResponses()
        analyzer = OpenAIAnalyzer.__new__(OpenAIAnalyzer)
        analyzer.client = type("Client", (), {"responses": responses})()
        analyzer.model = "test-model"
        result = analyzer.suggest_rules([{"id": 1, "role": "strategy", "chat_id": -1002,
                                          "message_id": 9, "body": "Открываем в 14"}])
        self.assertEqual(result[0]["evidence_ids"], [1])
        self.assertIs(responses.kwargs["store"], False)
        self.assertNotIn("tools", responses.kwargs)

    def test_openai_channel_draft_never_publishes_or_calls_tools(self):
        class FakeResponses:
            def create(self, **kwargs):
                self.kwargs = kwargs
                return type("Response", (), {"output_text": "♠️ Ждём вас на турнире!"})()

        responses = FakeResponses()
        analyzer = OpenAIAnalyzer.__new__(OpenAIAnalyzer)
        analyzer.client = type("Client", (), {"responses": responses})()
        analyzer.model = "test-model"
        draft = analyzer.draft_channel_post("Анонс турнира", ["♠️ Вчера было интересно"], "")
        self.assertIn("турнире", draft)
        self.assertIs(responses.kwargs["store"], False)
        self.assertNotIn("tools", responses.kwargs)


if __name__ == "__main__":
    unittest.main()


    def test_group_ai_runs_only_for_explicit_work_or_direct_dialogue(self):
        class CountingAnalyzer(Analyzer):
            def __init__(self):
                self.analysis_calls = []
                self.dialogue_calls = []

            def analyze(self, text: str, *, strategic: bool = False) -> Finding:
                self.analysis_calls.append((text, strategic))
                return Finding(False, "")

            def dialogue_turn(self, **kwargs):
                self.dialogue_calls.append(kwargs)
                return {"same_topic": True, "topic": "вода", "should_reply": False, "reply": ""}

        analyzer = CountingAnalyzer()
        _, store, agent = self.make(
            analyzer=analyzer, dialogue_analyzer=analyzer,
            dialogue_enabled=True, dialogue_chat_ids=frozenset({-1001}),
        )
        agent.process(group(1, -1001, 202, "Обычная реплика в рабочем чате"))
        self.assertEqual(analyzer.analysis_calls, [])
        self.assertEqual(analyzer.dialogue_calls, [])

        # A direct request is handled once by the dialogue model, not first
        # classified as a staff task and then sent to the dialogue model again.
        agent.process(group(2, -1001, 202, "Джек, проверь воду перед турниром"))
        self.assertEqual(analyzer.analysis_calls, [])
        self.assertEqual(len(analyzer.dialogue_calls), 1)

        # A genuine staff directive still enters the task-classification path.
        agent.process(group(3, -1001, 202, "Артём, нужно проверить воду перед турниром"))
        self.assertEqual(len(analyzer.analysis_calls), 1)
        self.assertEqual(len(analyzer.dialogue_calls), 1)

        # A mention after the staff name is still a direct JACK request and
        # must not be sent through task classification first.
        agent.process(group(4, -1001, 202, "Артём, Джек, проверь воду перед турниром"))
        self.assertEqual(len(analyzer.analysis_calls), 1)
        self.assertEqual(len(analyzer.dialogue_calls), 2)

    def test_express_continuation_requires_a_question_or_new_argument(self):
        class CountingAnalyzer(Analyzer):
            def __init__(self):
                self.analysis_calls = 0
                self.dialogue_calls = []

            def analyze(self, text: str, *, strategic: bool = False) -> Finding:
                self.analysis_calls += 1
                return Finding(False, "")

            def dialogue_turn(self, **kwargs):
                self.dialogue_calls.append(kwargs)
                return {"same_topic": True, "topic": "формат турнира", "should_reply": False, "reply": ""}

        analyzer = CountingAnalyzer()
        _, store, agent = self.make(
            analyzer=analyzer, dialogue_analyzer=analyzer,
            dialogue_enabled=True, dialogue_chat_ids=frozenset({-1002}),
        )
        store.conn.execute(
            "INSERT INTO dialogue_sessions(chat_id,topic) VALUES(?,?)",
            (-1002, "формат турнира"),
        )
        agent.process(group(1, -1002, 202, "Продолжаю ту же мысль"))
        self.assertEqual(analyzer.dialogue_calls, [])
        agent.process(group(2, -1002, 202, "А что если сделать отдельный формат?"))
        self.assertEqual(len(analyzer.dialogue_calls), 1)
        self.assertEqual(analyzer.analysis_calls, 0)

    def test_ordinary_audience_chatter_does_not_call_the_model(self):
        class CountingAudience(Analyzer):
            def __init__(self):
                self.calls = 0

            def analyze_audience(self, text: str) -> dict:
                self.calls += 1
                return super().analyze_audience(text)

        analyzer = CountingAudience()
        _, store, agent = self.make(analyzer=analyzer)
        agent.process(group(1, -1006, 202, "Привет всем"))
        self.assertEqual(analyzer.calls, 0)
        agent.process(group(2, -1006, 202, "Почему не начислили рейтинг?"))
        self.assertEqual(analyzer.calls, 1)
