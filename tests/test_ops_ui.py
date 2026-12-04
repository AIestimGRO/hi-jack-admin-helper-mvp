"""Owner-only Telegram UI contracts, including malicious and stale callbacks."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ops_agent.ai import Finding
from ops_agent.bot import deliver_pending, poll_once
from ops_agent.core import OperationsAgent, Settings, Store


class Analyzer:
    def analyze(self, text: str, *, strategic: bool = False) -> Finding:
        return Finding(True, "Заказать воду", "procurement", "normal")

    def draft_letter(self, brief: str, examples: list[str], rules: list[str]) -> str:
        return "Артём, привет! Пожалуйста, проверь остатки напитков и дай знать о заказе."


class Telegram:
    def __init__(self, events=None):
        self.events = events or []
        self.calls = []

    def call(self, method, payload):
        self.calls.append((method, payload))
        if method == "getUpdates":
            return self.events
        return {"message_id": len(self.calls)}


def message(update_id, sender, chat, text, *, private=True):
    return {"update_id": update_id, "message": {
        "message_id": update_id,
        "chat": {"id": chat, "type": "private" if private else "supergroup"},
        "from": {"id": sender, "is_bot": False}, "text": text,
    }}


def callback(update_id, sender, chat, data, *, private=True):
    return {"update_id": update_id, "callback_query": {
        "id": "cb-" + str(update_id),
        "from": {"id": sender, "is_bot": False},
        "message": {"message_id": update_id, "chat": {
            "id": chat, "type": "private" if private else "supergroup"}},
        "data": data,
    }}


class TelegramUITest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = Settings(owner_user_id=101,
                                 operations_chat_ids=frozenset({-1001}),
                                 database_path=Path(self.temp.name) / "ops.sqlite",
                                 sending_enabled=True)
        self.store = Store(self.settings.database_path)
        self.agent = OperationsAgent(self.settings, self.store, analyzer=Analyzer())

    def test_owner_start_presents_private_reply_keyboard(self):
        self.agent.process(message(1, 101, 101, "/start"))
        api = Telegram()
        deliver_pending(api, self.settings, self.store)
        payload = api.calls[0][1]
        self.assertEqual(payload["chat_id"], 101)
        self.assertTrue(payload["reply_markup"]["resize_keyboard"])
        labels = [button["text"] for row in payload["reply_markup"]["keyboard"] for button in row]
        self.assertIn("📋 Задачи", labels)
        self.assertNotIn("🔄 Обновления", labels)
        self.assertIn("🩺 Состояние", labels)
        self.assertNotIn("inline_keyboard", payload["reply_markup"])

    def test_tasks_menu_shows_buttons_for_real_pending_items(self):
        self.agent.process(message(1, 202, -1001, "Нужно заказать воду", private=False))
        self.agent.process(message(2, 101, 101, "📋 Задачи"))
        api = Telegram()
        deliver_pending(api, self.settings, self.store)
        payload = api.calls[0][1]
        self.assertEqual(payload["chat_id"], 101)
        buttons = [button for row in payload["reply_markup"]["inline_keyboard"] for button in row]
        self.assertIn("hj:approve:1", [button["callback_data"] for button in buttons])
        self.assertIn("hj:reject:1", [button["callback_data"] for button in buttons])

    def test_callback_only_owner_in_private_chat_can_approve(self):
        self.agent.process(message(1, 202, -1001, "Нужно заказать воду", private=False))
        self.agent.process(callback(2, 202, -1001, "hj:approve:1", private=False))
        self.agent.process(callback(3, 999, 999, "hj:approve:1"))
        self.agent.process(callback(4, 101, -1001, "hj:approve:1", private=False))
        self.assertEqual(self.store.get_item(1)["status"], "pending")
        self.agent.process(callback(5, 101, 101, "hj:approve:1"))
        self.agent.process(callback(5, 101, 101, "hj:approve:1"))
        self.assertEqual(self.store.get_item(1)["status"], "approved")
        self.assertEqual(self.store.conn.execute(
            "SELECT COUNT(*) FROM audit WHERE event_type='item_approved'"
        ).fetchone()[0], 1)

    def test_callback_poll_acknowledges_to_stop_telegram_spinner(self):
        self.agent.process(message(1, 202, -1001, "Нужно заказать воду", private=False))
        api = Telegram([callback(2, 101, 101, "hj:approve:1")])
        self.assertEqual(poll_once(api, self.settings, self.store, self.agent), 1)
        methods = [method for method, _ in api.calls]
        self.assertIn("answerCallbackQuery", methods)
        self.assertIn("callback_query", api.calls[0][1]["allowed_updates"])

    def test_malformed_callback_cannot_approve_or_send_to_group(self):
        self.agent.process(message(1, 202, -1001, "Нужно заказать воду", private=False))
        self.agent.process(callback(2, 101, 101, "hj:approve:1; rm -rf /"))
        self.agent.process(callback(3, 101, 101, "hj:approve:999"))
        self.assertEqual(self.store.get_item(1)["status"], "pending")
        self.assertFalse(any(row["target_chat_id"] == -1001
                             for row in self.store.pending_outgoing()))

    def test_existing_outbox_is_migrated_without_dropping_data(self):
        path = Path(self.temp.name) / "legacy.sqlite"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE outgoing(id INTEGER PRIMARY KEY,event_key TEXT UNIQUE,"
                     "target_chat_id INTEGER,reply_message_id INTEGER,text TEXT,sent_at TEXT)")
        conn.execute("INSERT INTO outgoing(event_key,target_chat_id,text) "
                     "VALUES('old',101,'keep')")
        conn.commit()
        conn.close()
        migrated = Store(path)
        row = migrated.conn.execute("SELECT text,reply_markup_json FROM outgoing WHERE event_key='old'").fetchone()
        self.assertEqual(row["text"], "keep")
        self.assertIsNone(row["reply_markup_json"])

    def test_letter_wizard_accepts_plain_text_without_slash_commands(self):
        settings = Settings(owner_user_id=101,
                            operations_chat_ids=frozenset({-1001}),
                            database_path=self.settings.database_path,
                            sending_enabled=True, writing_enabled=True)
        agent = OperationsAgent(settings, self.store, analyzer=Analyzer())
        agent.process(message(1, 101, 101, "✉️ Письма"))
        menu = self.store.conn.execute(
            "SELECT reply_markup_json FROM outgoing WHERE event_key='owner-response:1'"
        ).fetchone()[0]
        self.assertIn("hj:compose:letter", menu)
        agent.process(callback(2, 101, 101, "hj:compose:letter"))
        agent.process(message(3, 101, 101, "Напиши Артёму о проверке напитков к завтрашнему турниру"))
        self.assertEqual(self.store.conn.execute(
            "SELECT COUNT(*) FROM writing_drafts"
        ).fetchone()[0], 1)
        response = self.store.conn.execute(
            "SELECT text FROM outgoing WHERE event_key='owner-response:3'"
        ).fetchone()[0]
        self.assertIn("Черновик", response)

    def test_composer_is_never_activated_by_other_people(self):
        self.agent.process(callback(1, 999, 999, "hj:compose:sample"))
        self.agent.process(callback(2, 101, -1001, "hj:compose:sample", private=False))
        self.assertEqual(self.store.conn.execute(
            "SELECT COUNT(*) FROM owner_composer"
        ).fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
