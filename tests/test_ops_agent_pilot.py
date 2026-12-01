"""Safety-first tests for the standalone operations pilot."""

from __future__ import annotations

import tempfile
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from ops_agent.ai import Finding, OpenAIAnalyzer, RuleAnalyzer
from ops_agent.bot import deliver_pending, discover_chat_ids, poll_once, verify_bot_identity
from ops_agent.core import OperationsAgent, Settings, Store


def update(number: int, chat_id: int, user_id: int, text: str, *, private: bool = False) -> dict:
    return {
        "update_id": number,
        "message": {
            "message_id": number,
            "chat": {"id": chat_id, "type": "private" if private else "supergroup"},
            "from": {"id": user_id, "is_bot": False},
            "text": text,
        },
    }


class FakeAnalyzer:
    def analyze(self, text: str, *, strategic: bool = False) -> Finding:
        return Finding(True, "Проверить остатки", "procurement", "high")


class FakeAPI:
    def __init__(self, updates: list[dict] | None = None):
        self.updates = updates or []
        self.sent: list[tuple[str, dict]] = []

    def call(self, method: str, payload: dict) -> object:
        if method == "getUpdates":
            return self.updates
        if method == "getMe":
            return {"username": "HJackAI_bot"}
        self.sent.append((method, payload))
        return {"message_id": len(self.sent)}


class PilotTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def create(self, *, sending: bool = False):
        settings = Settings(
            owner_user_id=101,
            operations_chat_ids=frozenset({-1001}),
            strategy_chat_ids=frozenset({-1002}),
            dealer_chat_ids=frozenset({-1003}),
            database_path=Path(self.temp.name) / "pilot.sqlite",
            sending_enabled=sending,
        )
        store = Store(settings.database_path)
        agent = OperationsAgent(settings, store, analyzer=FakeAnalyzer())
        return settings, store, agent

    def test_only_allowlisted_groups_are_read(self) -> None:
        _, store, agent = self.create()
        agent.process(update(1, -999, 202, "Нужно заказать воду"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0], 0)
        agent.process(update(2, -1001, 202, "Нужно заказать воду"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0], 1)

    def test_duplicate_updates_are_idempotent(self) -> None:
        _, store, agent = self.create()
        event = update(2, -1001, 202, "Нужно заказать воду")
        agent.process(event)
        agent.process(event)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0], 1)

    def test_strategic_chat_is_read_only(self) -> None:
        _, store, agent = self.create(sending=True)
        agent.process(update(1, -1002, 202, "Утвердили бюджет на месяц"))
        agent.process(update(2, 101, 101, "/approve 1", private=True))
        agent.process(update(3, 101, 101, "/ask 1 Спросите совладельца", private=True))
        outbox = store.pending_outgoing()
        self.assertTrue(outbox)
        self.assertTrue(all(int(row["target_chat_id"]) == 101 for row in outbox))

    def test_only_owner_private_can_approve(self) -> None:
        _, store, agent = self.create(sending=True)
        agent.process(update(1, -1001, 202, "Нужно заказать воду"))
        agent.process(update(2, -1001, 202, "/approve 1"))
        agent.process(update(3, 999, 999, "/approve 1", private=True))
        self.assertEqual(store.get_item(1)["status"], "pending")
        agent.process(update(4, 101, 101, "/approve 1", private=True))
        self.assertEqual(store.get_item(1)["status"], "approved")

    def test_no_outgoing_when_sending_disabled(self) -> None:
        _, store, agent = self.create(sending=False)
        agent.process(update(1, -1001, 202, "Нужно заказать воду"))
        agent.process(update(2, 101, 101, "/approve 1", private=True))
        agent.process(update(3, 101, 101, "/ask 1 Когда доставят?", private=True))
        self.assertEqual(len(store.pending_outgoing()), 0)

    def test_approved_question_reaches_only_original_ops_group(self) -> None:
        settings, store, agent = self.create(sending=True)
        agent.process(update(1, -1001, 202, "Нужно заказать воду"))
        agent.process(update(2, 101, 101, "/approve 1", private=True))
        agent.process(update(3, 101, 101, "/ask 1 Когда доставят?", private=True))
        api = FakeAPI()
        deliver_pending(api, settings, store)
        group_messages = [data for method, data in api.sent if data["chat_id"] == -1001]
        self.assertEqual(len(group_messages), 1)
        self.assertIn("Когда доставят?", group_messages[0]["text"])
        self.assertEqual(group_messages[0]["reply_parameters"]["message_id"], 1)
        self.assertFalse(any(data["chat_id"] == -1002 for _, data in api.sent))

    def test_polling_offset_and_outbox_on_fake_telegram(self) -> None:
        settings, store, agent = self.create(sending=True)
        api = FakeAPI([
            update(10, -1001, 202, "Нужно заказать воду"),
            update(11, 101, 101, "/digest", private=True),
        ])
        self.assertEqual(poll_once(api, settings, store, agent), 2)
        self.assertEqual(store.polling_offset(), 12)
        self.assertEqual(len(api.sent), 1)
        self.assertEqual(api.sent[0][1]["chat_id"], 101)
        self.assertEqual(len(store.pending_outgoing()), 0)

    def test_chat_id_discovery_never_exposes_message_text(self) -> None:
        api = FakeAPI([update(1, -1001, 202, "Confidential employee message")])
        self.assertEqual(discover_chat_ids(api), [(-1001, "supergroup", 202)])

    def test_existing_product_bot_token_would_be_rejected(self) -> None:
        api = FakeAPI()
        self.assertEqual(verify_bot_identity(api, "@HJackAI_bot"), "HJackAI_bot")
        with self.assertRaises(RuntimeError):
            verify_bot_identity(api, "JACKSIDE_Bot")

    def test_invalid_config_blocks_overlapping_chats(self) -> None:
        with self.assertRaises(ValueError):
            Settings(owner_user_id=101, operations_chat_ids=frozenset({-1}),
                     strategy_chat_ids=frozenset({-1}))

    def test_rule_analyzer_does_not_treat_smalltalk_as_task(self) -> None:
        analyzer = RuleAnalyzer()
        self.assertFalse(analyzer.analyze("Всем добрый вечер").actionable)
        self.assertTrue(analyzer.analyze("Нужно проверить остатки воды").actionable)

    def test_ai_analyzer_has_no_tools_and_only_returns_candidate(self) -> None:
        class FakeResponses:
            def create(self, **kwargs):
                self.kwargs = kwargs
                return type("Response", (), {
                    "output_text": '{"actionable":true,"summary":"Проверить поставку",'
                                   '"kind":"procurement","priority":"normal"}'
                })()

        client = type("Client", (), {"responses": FakeResponses()})()
        analyzer = OpenAIAnalyzer.__new__(OpenAIAnalyzer)
        analyzer.client = client
        analyzer.model = "test-model"
        decision = analyzer.analyze("Нужно проверить поставку")
        self.assertTrue(decision.actionable)
        self.assertEqual(decision.summary, "Проверить поставку")
        self.assertFalse(client.responses.kwargs["store"])
        self.assertNotIn("tools", client.responses.kwargs)

    def test_ai_analyzer_can_use_an_explicit_compatible_api(self) -> None:
        captured = {}

        class FakeClient:
            def __init__(self, **kwargs):
                captured.update(kwargs)

        with patch.dict(sys.modules, {"openai": types.SimpleNamespace(OpenAI=FakeClient)}):
            analyzer = OpenAIAnalyzer(
                model="test-model",
                base_url="https://api.example.test/v1",
                api_key="test-only-secret",
            )
        self.assertEqual(analyzer.model, "test-model")
        self.assertEqual(captured["base_url"], "https://api.example.test/v1")
        self.assertEqual(captured["api_key"], "test-only-secret")

    def test_custom_api_rejects_missing_dedicated_key(self) -> None:
        with self.assertRaisesRegex(ValueError, "HJOPS_AI_API_KEY"):
            OpenAIAnalyzer(base_url="https://api.example.test/v1")

    def test_settings_accept_optional_compatible_api_url(self) -> None:
        with patch.dict(os.environ, {
            "HJOPS_OWNER_USER_ID": "101",
            "HJOPS_OPERATIONS_CHAT_IDS": "-1001",
            "HJOPS_AI_BASE_URL": "https://api.example.test/v1",
        }, clear=True):
            settings = Settings.from_env()
        self.assertEqual(settings.ai_base_url, "https://api.example.test/v1")
        self.assertFalse(settings.ai_enabled)


if __name__ == "__main__":
    unittest.main()
