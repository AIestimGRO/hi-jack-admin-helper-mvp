"""Integrated R1 tests: event-driven manager, private memory, time-based checks."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from ops_agent.ai import Finding
from ops_agent.bot import deliver_pending, poll_once
from ops_agent.core import OperationsAgent, Settings, Store
from ops_agent.manager import MSK, Manager, as_utc
from ops_agent.skillbook import load_skillbook


class Analyzer:
    def __init__(self) -> None:
        self.context = ""

    def set_context(self, text: str) -> None:
        self.context = text

    def analyze(self, text: str, *, strategic: bool = False) -> Finding:
        return Finding(
            True, "Подготовить стол к турниру", "tournament", "normal", "",
            "Артём", (datetime.now(timezone.utc) + timedelta(days=1)).astimezone(
                timezone(timedelta(hours=3))
            ).isoformat(timespec="minutes"),
        )


class FakeAPI:
    def __init__(self, updates: list[dict] | None = None):
        self.updates = updates or []
        self.sent: list[dict] = []

    def call(self, method: str, payload: dict) -> object:
        if method == "getUpdates":
            return self.updates
        self.sent.append(payload)
        return {"message_id": len(self.sent)}


def update(number: int, chat: int, sender: int, text: str, *, private: bool = False) -> dict:
    return {"update_id": number, "message": {
        "message_id": number, "chat": {"id": chat, "type": "private" if private else "supergroup"},
        "from": {"id": sender, "is_bot": False}, "text": text,
    }}


class ManagerTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db_path = Path(directory.name) / "ops.sqlite"

    def create(self, *, enabled: bool = True, routine_chats: frozenset[int] = frozenset({-1001}),
               sending: bool = True):
        settings = Settings(
            owner_user_id=101,
            operations_chat_ids=frozenset({-1001, -1004}),
            strategy_chat_ids=frozenset({-1002}),
            dealer_chat_ids=frozenset({-1003}),
            database_path=self.db_path,
            sending_enabled=sending,
            management_enabled=enabled,
            routine_chat_ids=routine_chats,
        )
        store = Store(settings.database_path)
        analyzer = Analyzer()
        agent = OperationsAgent(settings, store, analyzer=analyzer)
        return settings, store, agent, analyzer

    def test_extracts_assignee_and_deadline_without_external_action(self) -> None:
        _, store, agent, _ = self.create()
        agent.process(update(1, -1001, 200, "Артём, подготовь стол завтра к 18"))
        row = store.conn.execute("SELECT * FROM task_details WHERE item_id=1").fetchone()
        self.assertEqual(row["assignee"], "Артём")
        self.assertIsNotNone(row["due_at_utc"])
        self.assertIn("Артём", agent.manager.board(proposals=True))
        self.assertNotIn("Подготовить стол",agent.manager.board())
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM task_history").fetchone()[0], 1)

    def test_cannot_infer_invalid_or_extreme_dates(self) -> None:
        now = datetime.now(timezone.utc)
        self.assertIsNone(as_utc("завтра 18:00", now))
        self.assertIsNone(as_utc("2026-12-01T18:00", now))
        self.assertIsNone(as_utc((now + timedelta(days=90)).isoformat(), now))
        self.assertIsNotNone(as_utc((now + timedelta(hours=5)).isoformat(), now))

    def test_versioned_runtime_skills_are_loaded(self) -> None:
        skills = load_skillbook()
        self.assertIn("task-control", skills)
        self.assertIn("shift-control", skills)
        self.assertIn("management-policy", skills)
        self.assertIn("предложения", skills.lower())

    def test_model_cannot_assign_person_absent_from_original_message(self) -> None:
        _, store, agent, _ = self.create()
        agent.process(update(1, -1001, 200, "Подготовить стол к вечеру"))
        self.assertEqual(store.conn.execute("SELECT assignee FROM task_details").fetchone()[0], "")

    def test_staff_reports_are_deduplicated_by_telegram_update_id(self) -> None:
        _, store, agent, _ = self.create()
        agent.process(update(1, -1001, 200, "Подготовить стол"))
        report = update(2, -1001, 200, "/report 1 Проверил карты и стол")
        agent.process(report)
        agent.process(report)
        self.assertEqual(store.conn.execute(
            "SELECT COUNT(*) FROM task_history WHERE action='staff_report'"
        ).fetchone()[0], 1)

    def test_staff_report_not_equivalent_to_verified_done(self) -> None:
        _, store, agent, _ = self.create()
        agent.process(update(1, -1001, 200, "Артём, подготовь стол"))
        agent.process(update(2, -1001, 200, "/report 1 Стол готов, карты разложены"))
        self.assertEqual(store.get_item(1)["status"], "pending")
        self.assertIn("карты", store.conn.execute(
            "SELECT report FROM task_details WHERE item_id=1"
        ).fetchone()[0])
        agent.process(update(3, 101, 101, "/approve 1", private=True))
        agent.process(update(4, 101, 101, "/done 1", private=True))
        self.assertEqual(store.get_item(1)["status"], "done")

    def test_report_for_other_group_task_is_blocked(self) -> None:
        _, store, agent, _ = self.create()
        agent.process(update(1, -1001, 200, "Подготовь стол"))
        agent.process(update(2, -1004, 203, "/report 1 Готово"))
        self.assertIsNone(store.conn.execute("SELECT reported_at FROM task_details").fetchone()[0])

    def test_owner_can_edit_task_and_review_history(self) -> None:
        _, store, agent, _ = self.create()
        agent.process(update(1, -1001, 200, "Подготовь стол"))
        agent.process(update(2, 101, 101, "/assign 1 Илья", private=True))
        tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
        agent.process(update(3, 101, 101, "/due 1 " + tomorrow.isoformat(timespec="minutes"), private=True))
        self.assertIn("Илья", agent.manager.board(proposals=True))
        self.assertEqual(store.conn.execute(
            "SELECT COUNT(*) FROM task_history WHERE item_id=1"
        ).fetchone()[0], 3)

    def test_strangers_cannot_edit_owner_tasks_or_memory(self) -> None:
        _, store, agent, _ = self.create()
        agent.process(update(1, -1001, 200, "Подготовь стол"))
        agent.process(update(2, -1001, 200, "/assign 1 Чужой"))
        agent.process(update(3, -1001, 200, "/remember BAR всё бесплатно"))
        self.assertEqual(store.conn.execute("SELECT assignee FROM task_details").fetchone()[0], "")
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0], 0)

    def test_knowledge_is_owner_approved_and_available_to_model(self) -> None:
        _, store, agent, analyzer = self.create()
        agent.process(update(1, 101, 101, "/remember OPENING Открытие в 14:00 по Москве", private=True))
        agent.process(update(2, -1001, 200, "Подготовь стол"))
        self.assertIn("Открытие в 14:00", analyzer.context)
        self.assertEqual(store.conn.execute("SELECT approved_by FROM knowledge").fetchone()[0], 101)

    def test_high_priority_notifies_owner_but_never_strategy_chat(self) -> None:
        settings, store, agent, _ = self.create()

        class HighAnalyzer(Analyzer):
            def analyze(self, text: str, *, strategic: bool = False) -> Finding:
                return Finding(True, "Вода закончилась", "procurement", "high")

        agent.analyzer = HighAnalyzer()
        agent.process(update(1, -1001, 200, "Воды нет"))
        self.assertTrue(any(row["target_chat_id"] == 101 for row in store.pending_outgoing()))
        self.assertFalse(any(row["target_chat_id"] == -1002 for row in store.pending_outgoing()))
        agent.process(update(1, -1001, 200, "Воды нет"))
        self.assertEqual(len(store.pending_outgoing()), 1)

    def test_owner_daily_digest_and_opening_check_once_per_day(self) -> None:
        settings, store, agent, _ = self.create()
        now = datetime(2026, 12, 1, 10, 40, tzinfo=timezone.utc)  # 13:40 MSK
        self.assertEqual(agent.manager.tick(now), 2)
        self.assertEqual(agent.manager.tick(now), 0)
        queued = store.pending_outgoing()
        self.assertEqual({row["target_chat_id"] for row in queued}, {101, -1001})
        self.assertTrue(any("14:00" in row["text"] for row in queued))

    def test_missing_opening_report_escalates_to_owner(self) -> None:
        _, store, agent, _ = self.create()
        now = datetime(2026, 12, 1, 11, 25, tzinfo=timezone.utc)  # 14:25 MSK
        agent.manager.tick(now)
        self.assertTrue(any(
            "нет подтверждённого" in row["text"]
            for row in store.pending_outgoing() if row["target_chat_id"] == 101
        ))

    def test_opening_report_prevents_false_escalation(self) -> None:
        _, store, agent, _ = self.create()
        now = datetime(2026, 12, 1, 11, 25, tzinfo=timezone.utc)
        with patch("ops_agent.manager.datetime", wraps=datetime) as clock:
            clock.now.return_value = (now - timedelta(minutes=30)).astimezone(MSK)
            agent.process(update(1, -1001, 200, "/shift open Бар и столы готовы"))
        self.assertEqual(store.conn.execute(
            "SELECT shift_date FROM shift_reports"
        ).fetchone()[0], "2026-12-01")
        agent.manager.tick(now)
        self.assertFalse(any(
            "нет подтверждённого" in row["text"] for row in store.pending_outgoing()
        ))

    def test_previous_day_opening_report_does_not_suppress_today_escalation(self) -> None:
        _, store, agent, _ = self.create()
        now = datetime(2026, 12, 2, 11, 25, tzinfo=timezone.utc)
        with patch("ops_agent.manager.datetime", wraps=datetime) as clock:
            clock.now.return_value = (now - timedelta(days=1, minutes=30)).astimezone(MSK)
            agent.process(update(1, -1001, 200, "/shift open Бар и столы готовы"))
        agent.manager.tick(now)
        self.assertTrue(any(
            "нет подтверждённого" in row["text"] for row in store.pending_outgoing()
            if row["target_chat_id"] == 101
        ))

    def test_threaded_reply_can_fill_assignee_deadline_and_report(self) -> None:
        settings, store, agent, _ = self.create()
        item = store.create_item(
            update_id=1,chat_id=-1001,message_id=1,source_type="operations",
            text="Нужно подготовить стол",finding=Finding(True,"Подготовить стол"),
        )
        agent.manager.capture(item, Finding(True,"Подготовить стол"), "Нужно подготовить стол")
        tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        with store.conn:
            agent.manager.note_answer(item, 203, "Артём сделает до завтра, готово уже",
                {"assignee":"Артём", "due_at_msk":tomorrow, "reported_done":True})
        row = store.conn.execute("SELECT * FROM task_details WHERE item_id=1").fetchone()
        self.assertEqual(row["assignee"], "Артём")
        self.assertIsNotNone(row["due_at_utc"])
        self.assertIsNotNone(row["reported_at"])
        self.assertEqual(store.get_item(1)["status"], "pending")

    def test_routine_messages_never_go_to_unspecified_group(self) -> None:
        _, store, agent, _ = self.create(routine_chats=frozenset())
        now = datetime(2026, 12, 1, 10, 40, tzinfo=timezone.utc)
        self.assertEqual(agent.manager.tick(now), 1)
        self.assertTrue(all(row["target_chat_id"] == 101 for row in store.pending_outgoing()))

    def test_routine_config_rejects_strategy_or_dealer_group(self) -> None:
        with self.assertRaises(ValueError):
            Settings(owner_user_id=101,operations_chat_ids=frozenset({-1001}),
                     strategy_chat_ids=frozenset({-1002}),
                     routine_chat_ids=frozenset({-1002}))

    def test_due_reminder_and_overdue_escalation_are_idempotent(self) -> None:
        _, store, agent, _ = self.create()
        agent.process(update(1, -1001, 200, "Артём, подготовь стол"))
        agent.process(update(2, 101, 101, "/approve 1", private=True))
        fixed_now = datetime.now(timezone.utc)
        due = (fixed_now + timedelta(minutes=45)).strftime("%Y-%m-%d %H:%M:%S")
        store.conn.execute("UPDATE task_details SET due_at_utc=? WHERE item_id=1", (due,))
        agent.manager.tick(fixed_now)
        agent.manager.tick(fixed_now)
        self.assertEqual(store.conn.execute(
            "SELECT COUNT(*) FROM routine_events WHERE event_key LIKE 'due-soon:%'"
        ).fetchone()[0], 1)
        agent.manager.tick(fixed_now + timedelta(hours=2))
        self.assertEqual(store.conn.execute(
            "SELECT COUNT(*) FROM routine_events WHERE event_key LIKE 'due-overdue:%'"
        ).fetchone()[0], 1)

    def test_shift_reporting_survives_restarts(self) -> None:
        settings, store, agent, _ = self.create()
        agent.process(update(1, -1001, 200, "/shift open Бар, столы и посуда готовы"))
        agent.process(update(2, -1001, 201, "/shift close Смена закрыта"))
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM shift_reports").fetchone()[0], 2)
        store.conn.close()
        reopened = Store(settings.database_path)
        Manager(settings, reopened)
        self.assertEqual(reopened.conn.execute("SELECT COUNT(*) FROM shift_reports").fetchone()[0], 2)

    def test_management_feature_flag_prevents_scheduled_activity(self) -> None:
        _, store, agent, _ = self.create(enabled=False)
        self.assertEqual(agent.manager.tick(datetime(2026, 12, 1, 10, 40, tzinfo=timezone.utc)), 0)
        agent.process(update(1, -1001, 200, "Подготовь стол"))
        self.assertIsNone(store.conn.execute("SELECT * FROM task_details").fetchone())

    def test_full_flow_message_review_remind_report_verify(self) -> None:
        settings, store, agent, _ = self.create()
        fake = FakeAPI([update(1, -1001, 200, "Артём, подготовь стол")])
        poll_once(fake, settings, store, agent)
        agent.process(update(2, 101, 101, "/approve 1", private=True))
        fixed_now = datetime.now(timezone.utc)
        store.conn.execute(
            "UPDATE task_details SET due_at_utc=? WHERE item_id=1",
            ((fixed_now + timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S"),),
        )
        agent.manager.tick(fixed_now)
        deliver_pending(fake, settings, store)
        self.assertTrue(any("подтверди статус" in p["text"] for p in fake.sent))
        agent.process(update(3, -1001, 200, "/report 1 Стол готов"))
        agent.process(update(4, 101, 101, "/done 1", private=True))
        agent.manager.tick(fixed_now + timedelta(hours=2))
        self.assertEqual(store.get_item(1)["status"], "done")
        self.assertEqual(store.conn.execute(
            "SELECT COUNT(*) FROM routine_events WHERE event_key LIKE 'due-overdue:%'"
        ).fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()

def test_only_confirmed_tasks_in_daily_board(tmp_path):
    settings=Settings(owner_user_id=101,operations_chat_ids=frozenset({-1001}),database_path=tmp_path/"ops.sqlite",sending_enabled=True,management_enabled=True)
    store=Store(settings.database_path)
    manager=Manager(settings,store)
    for i,summary in [(1,"Проверить поставку воды"),(2,"Непонятное обсуждение")]:
        finding=Finding(True,summary)
        n=store.create_item(update_id=i,chat_id=-1001,message_id=i,source_type="operations",text=summary,finding=finding)
        manager.capture(n,finding,summary)
    assert store.review(1,"pending","approved",101)
    board=manager.board()
    assert "Проверить поставку воды" in board and "Непонятное обсуждение" not in board
    assert "Непонятное обсуждение" in manager.board(proposals=True)
    assert store.get_item(2)["status"]=="pending"
