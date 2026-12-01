"""Owner-only training and drafts, with no external delivery or style leakage."""

from __future__ import annotations

import tempfile
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from ops_agent.ai import Finding, OpenAIAnalyzer
from ops_agent.core import OperationsAgent, Settings, Store
from ops_agent.writing import WritingDesk
from ops_agent.skillbook import load_skillbook


EXAMPLE = (
    "Артём, привет! Давай сегодня проверим остатки воды и колы, чтобы завтра "
    "перед турниром не выяснилось, что опять чего-то не хватает. Спасибо!"
)
CORRECTION = (
    "Илья, привет! Посмотри, пожалуйста, сколько у нас реально осталось колы. "
    "Если меньше двух ящиков, напиши мне сегодня до вечера."
)


def update(number: int, chat: int, sender: int, text: str, *, private: bool = True) -> dict:
    return {"update_id": number, "message": {
        "message_id": number, "chat": {"id": chat, "type": "private" if private else "supergroup"},
        "from": {"id": sender, "is_bot": False}, "text": text,
    }}


class FakeWriter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []

    def analyze(self, text: str, *, strategic: bool = False) -> Finding:
        return Finding(False, "")

    def draft_letter(self, brief: str, examples: list[str], rules: list[str]) -> str:
        self.calls.append((brief, tuple(examples), tuple(rules)))
        return "Привет! Проверим сегодня напитки, пожалуйста. Если что-то заканчивается, напиши."


class WritingDeskTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "ops.sqlite"

    def create(self, *, enabled: bool = True, sending: bool = True, writer=None):
        settings = Settings(
            owner_user_id=101,
            operations_chat_ids=frozenset({-1001}),
            strategy_chat_ids=frozenset({-1002}),
            database_path=self.path,
            sending_enabled=sending,
            writing_enabled=enabled,
        )
        store = Store(settings.database_path)
        writer = writer if writer is not None else FakeWriter()
        return settings, store, OperationsAgent(settings, store, analyzer=writer), writer

    def replies(self, store: Store) -> list[str]:
        return [row["text"] for row in store.pending_outgoing()]

    def test_owner_explicitly_trains_and_forgets_a_sample(self) -> None:
        _, store, agent, _ = self.create()
        agent.process(update(1, 101, 101, "/style_add " + EXAMPLE))
        agent.process(update(1, 101, 101, "/style_add " + EXAMPLE))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM writing_samples").fetchone()[0], 1)
        agent.process(update(2, 101, 101, "/style_list"))
        self.assertIn("Образцов: 1", self.replies(store)[-1])
        self.assertNotIn(EXAMPLE, self.replies(store)[-1])
        agent.process(update(3, 101, 101, "/style_forget 1"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM writing_samples").fetchone()[0], 0)
        self.assertTrue(all(row["target_chat_id"] == 101 for row in store.pending_outgoing()))

    def test_draft_uses_examples_and_owner_correction_becomes_new_training(self) -> None:
        _, store, agent, writer = self.create()
        agent.process(update(1, 101, 101, "/style_add " + EXAMPLE))
        agent.process(update(2, 101, 101, "/style_rule Пиши просто, без канцелярита."))
        agent.process(update(3, 101, 101, "/letter Напиши Илье о проверке напитков перед турниром"))
        self.assertEqual(len(writer.calls), 1)
        self.assertIn(EXAMPLE, writer.calls[0][1])
        self.assertIn("без канцелярита", writer.calls[0][2][0])
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM writing_drafts").fetchone()[0], 1)
        self.assertIn("Черновик #1", self.replies(store)[-1])
        agent.process(update(4, 101, 101, "/letter_edit 1 " + CORRECTION))
        agent.process(update(4, 101, 101, "/letter_edit 1 " + CORRECTION))
        self.assertEqual(store.conn.execute(
            "SELECT COUNT(*) FROM writing_samples WHERE source_draft_id=1"
        ).fetchone()[0], 1)
        agent.process(update(5, 101, 101, "/letter Напиши напоминание Артёму о поставке"))
        self.assertIn(CORRECTION, writer.calls[-1][1])
        agent.process(update(6, 101, 101, "/letter_show 1"))
        self.assertIn(CORRECTION, self.replies(store)[-1])
        self.assertTrue(all(row["target_chat_id"] == 101 for row in store.pending_outgoing()))

    def test_nonowners_and_groups_cannot_train_or_generate_letters(self) -> None:
        _, store, agent, writer = self.create()
        agent.process(update(1, 999, 999, "/style_add " + EXAMPLE))
        agent.process(update(2, -1001, 202, "/style_add " + EXAMPLE, private=False))
        agent.process(update(3, -1002, 203, "/letter Напиши письмо", private=False))
        agent.process(update(4, -1001, 101, "/letter Напиши письмо", private=False))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM writing_samples").fetchone()[0], 0)
        self.assertEqual(len(writer.calls), 0)
        self.assertFalse(any(row["target_chat_id"] != 101 for row in store.pending_outgoing()))

    def test_feature_flag_and_missing_writer_fail_closed(self) -> None:
        _, store, agent, writer = self.create(enabled=False)
        agent.process(update(1, 101, 101, "/style_add " + EXAMPLE))
        agent.process(update(2, 101, 101, "/letter Напиши письмо Артёму"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM writing_samples").fetchone()[0], 0)
        self.assertEqual(len(writer.calls), 0)
        self.assertTrue(any("выключен" in s for s in self.replies(store)))

        class NoWriter:
            def analyze(self, text: str, *, strategic: bool = False) -> Finding:
                return Finding(False, "")

        # A separate database avoids cross-agent state in this one test.
        _, second_store, second_agent, _ = self.create(enabled=True, writer=NoWriter())
        second_agent.process(update(3, 101, 101, "/letter Напиши письмо Артёму"))
        self.assertIn("нужно включить GPT", self.replies(second_store)[-1])

    def test_invalid_sample_and_secret_are_not_stored(self) -> None:
        _, store, agent, _ = self.create()
        agent.process(update(1, 101, 101, "/style_add Привет"))
        agent.process(update(2, 101, 101, "/style_add " + EXAMPLE + " OPENAI_API_KEY=sk-secret"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM writing_samples").fetchone()[0], 0)

    def test_deleted_draft_removes_its_learned_correction(self) -> None:
        _, store, agent, writer = self.create()
        agent.process(update(1, 101, 101, "/letter Напиши письмо о поставке воды"))
        agent.process(update(2, 101, 101, "/letter_edit 1 " + CORRECTION))
        agent.process(update(3, 101, 101, "/letter_forget 1"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM writing_drafts").fetchone()[0], 0)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM writing_samples").fetchone()[0], 0)
        agent.process(update(4, 101, 101, "/letter Напиши письмо о поставке воды"))
        self.assertNotIn(CORRECTION, writer.calls[-1][1])

    def test_multiline_telegram_commands_are_parsed(self) -> None:
        _, store, agent, writer = self.create()
        agent.process(update(1, 101, 101, "/style_add\n" + EXAMPLE))
        agent.process(update(2, 101, 101, "/letter\nНапиши Илье о напитках перед турниром"))
        agent.process(update(3, 101, 101, "/letter_edit 1\n" + CORRECTION))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM writing_samples").fetchone()[0], 2)
        self.assertEqual(store.conn.execute(
            "SELECT latest_text FROM writing_drafts WHERE id=1"
        ).fetchone()[0], CORRECTION)
        self.assertEqual(len(writer.calls), 1)

    def test_owner_can_correct_draft_without_exceeding_style_storage_cap(self) -> None:
        _, store, agent, _ = self.create()
        for i in range(1, 51):
            agent.process(update(i, 101, 101, "/style_add " + EXAMPLE + f" ({i})"))
        agent.process(update(51, 101, 101, "/letter Напиши Илье о запасах воды"))
        agent.process(update(52, 101, 101, "/letter_edit 1 " + CORRECTION))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM writing_samples").fetchone()[0], 50)
        self.assertEqual(store.conn.execute(
            "SELECT latest_text FROM writing_drafts WHERE id=1"
        ).fetchone()[0], CORRECTION)
        response = store.conn.execute(
            "SELECT text FROM outgoing WHERE event_key='owner-response:52'"
        ).fetchone()[0]
        self.assertIn("стиль не обновлён", response)

    def test_reopening_existing_ops_database_keeps_work_items_and_samples(self) -> None:
        settings, store, agent, _ = self.create()
        agent.process(update(1, 101, 101, "/style_add " + EXAMPLE))
        store.conn.execute("INSERT INTO processed_updates(update_id) VALUES(99)")
        store.conn.commit()
        store.conn.close()
        reopened = Store(settings.database_path)
        WritingDesk(settings, reopened, FakeWriter())
        self.assertEqual(reopened.conn.execute("SELECT COUNT(*) FROM writing_samples").fetchone()[0], 1)
        self.assertEqual(reopened.conn.execute("SELECT COUNT(*) FROM processed_updates").fetchone()[0], 2)

    def test_feature_flag_defaults_off_and_is_explicitly_configurable(self) -> None:
        with patch.dict(os.environ, {
            "HJOPS_OWNER_USER_ID": "101", "HJOPS_OPERATIONS_CHAT_IDS": "-1001",
        }, clear=True):
            self.assertFalse(Settings.from_env().writing_enabled)
        with patch.dict(os.environ, {
            "HJOPS_OWNER_USER_ID": "101", "HJOPS_OPERATIONS_CHAT_IDS": "-1001",
            "HJOPS_WRITING_ENABLED": "true",
        }, clear=True):
            self.assertTrue(Settings.from_env().writing_enabled)

    def test_writing_skill_not_mixed_into_operational_classification(self) -> None:
        operational = load_skillbook(selected={"task-control", "shift-control", "management-policy"})
        writing = load_skillbook(selected={"writing-style"})
        self.assertIn("writing-style", writing)
        self.assertIn("Черновики", writing)
        self.assertNotIn("writing-style", operational)

    def test_model_drafting_has_no_tools_and_no_response_storage(self) -> None:
        class FakeResponses:
            def create(self, **kwargs):
                self.kwargs = kwargs
                return type("Response", (), {"output_text": "Илья, привет! Проверь колу сегодня."})()

        client = type("Client", (), {"responses": FakeResponses()})()
        analyzer = OpenAIAnalyzer.__new__(OpenAIAnalyzer)
        analyzer.client = client
        analyzer.model = "test-model"
        drafted = analyzer.draft_letter(
            "Попросить Илью проверить колу", [EXAMPLE], ["Пиши коротко"],
        )
        self.assertIn("Илья", drafted)
        request = client.responses.kwargs
        self.assertFalse(request["store"])
        self.assertNotIn("tools", request)
        self.assertIn(EXAMPLE, request["input"])
        self.assertIn("не выдумывай", request["instructions"].lower())


if __name__ == "__main__":
    unittest.main()
