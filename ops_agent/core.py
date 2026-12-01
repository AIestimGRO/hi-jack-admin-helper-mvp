"""Telegram-independent operation controls and persistent review queue.

No action in this module can update iiko, JACKSIDE, ratings, suppliers or payments.
Only the verified owner can approve work items and request a group reply.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .ai import Analyzer, Finding, RuleAnalyzer

log = logging.getLogger(__name__)


def _ids(value: str) -> frozenset[int]:
    return frozenset(int(v.strip()) for v in value.split(",") if v.strip())


def _enabled(value: str) -> bool:
    return value.strip().casefold() in {"true", "1", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    owner_user_id: int
    operations_chat_ids: frozenset[int]
    strategy_chat_ids: frozenset[int] = frozenset()
    dealer_chat_ids: frozenset[int] = frozenset()
    database_path: Path = Path("data/hj-ops-agent.sqlite")
    sending_enabled: bool = False
    ai_enabled: bool = False
    strategy_ai_enabled: bool = False
    model: str = "gpt-6.2-sol"
    ai_base_url: str = ""

    def __post_init__(self) -> None:
        if self.owner_user_id <= 0:
            raise ValueError("An explicit positive owner Telegram user ID is required")
        if not self.operations_chat_ids:
            raise ValueError("At least one operations chat ID must be configured")
        sets = (self.operations_chat_ids, self.strategy_chat_ids, self.dealer_chat_ids)
        if any(sets[i] & sets[j] for i in range(3) for j in range(i + 1, 3)):
            raise ValueError("Operations, strategy and dealer chat IDs must not overlap")
        if self.owner_user_id in self.allowed_group_ids:
            raise ValueError("The owner user ID must not be used as a group ID")

    @property
    def allowed_group_ids(self) -> frozenset[int]:
        return self.operations_chat_ids | self.strategy_chat_ids | self.dealer_chat_ids

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            owner_user_id=int(os.environ.get("HJOPS_OWNER_USER_ID", "0")),
            operations_chat_ids=_ids(os.environ.get("HJOPS_OPERATIONS_CHAT_IDS", "")),
            strategy_chat_ids=_ids(os.environ.get("HJOPS_STRATEGY_CHAT_IDS", "")),
            dealer_chat_ids=_ids(os.environ.get("HJOPS_DEALER_CHAT_IDS", "")),
            database_path=Path(os.environ.get("HJOPS_DATABASE_PATH", "data/hj-ops-agent.sqlite")),
            sending_enabled=_enabled(os.environ.get("HJOPS_SENDING_ENABLED", "false")),
            ai_enabled=_enabled(os.environ.get("HJOPS_AI_ENABLED", "false")),
            strategy_ai_enabled=_enabled(os.environ.get("HJOPS_STRATEGY_AI_ENABLED", "false")),
            model=os.environ.get("HJOPS_MODEL", "gpt-6.2-sol"),
            ai_base_url=os.environ.get("HJOPS_AI_BASE_URL", "").strip(),
        )


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        newly_created = not path.exists()
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        if newly_created and os.name == "posix":
            os.chmod(path, 0o600)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS processed_updates (
                update_id INTEGER PRIMARY KEY,
                processed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS polling_cursor (
                id INTEGER PRIMARY KEY CHECK(id=1),
                next_update_id INTEGER NOT NULL DEFAULT 0
            );
            INSERT OR IGNORE INTO polling_cursor(id,next_update_id) VALUES(1,0);
            CREATE TABLE IF NOT EXISTS work_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                update_id INTEGER NOT NULL UNIQUE,
                source_chat_id INTEGER NOT NULL,
                source_message_id INTEGER NOT NULL,
                source_type TEXT NOT NULL,
                source_text TEXT NOT NULL,
                summary TEXT NOT NULL,
                category TEXT NOT NULL,
                priority TEXT NOT NULL CHECK(priority IN ('normal','high')),
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending','approved','rejected','done')),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                reviewed_at TEXT
            );
            CREATE TABLE IF NOT EXISTS outgoing (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_key TEXT NOT NULL UNIQUE,
                target_chat_id INTEGER NOT NULL,
                reply_message_id INTEGER,
                text TEXT NOT NULL,
                sent_at TEXT
            );
            CREATE TABLE IF NOT EXISTS audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                actor_user_id INTEGER,
                item_id INTEGER,
                recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

    def record_update(self, update_id: int) -> bool:
        cursor = self.conn.execute(
            "INSERT OR IGNORE INTO processed_updates(update_id) VALUES(?)", (update_id,)
        )
        return cursor.rowcount == 1

    def polling_offset(self) -> int:
        row = self.conn.execute(
            "SELECT next_update_id FROM polling_cursor WHERE id=1"
        ).fetchone()
        return int(row[0])

    def advance_offset(self, next_update_id: int) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE polling_cursor SET next_update_id=MAX(next_update_id, ?) WHERE id=1",
                (next_update_id,),
            )

    def create_item(
        self, *, update_id: int, chat_id: int, message_id: int,
        source_type: str, text: str, finding: Finding,
    ) -> int:
        cursor = self.conn.execute(
            """INSERT INTO work_items
               (update_id,source_chat_id,source_message_id,source_type,source_text,
                summary,category,priority)
               VALUES(?,?,?,?,?,?,?,?)""",
            (update_id, chat_id, message_id, source_type, text[:4000],
             finding.summary[:350], finding.kind, finding.priority),
        )
        return int(cursor.lastrowid)

    def queue(self, key: str, chat_id: int, text: str, reply_to: int | None = None) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO outgoing(event_key,target_chat_id,reply_message_id,text) "
            "VALUES(?,?,?,?)", (key, chat_id, reply_to, text[:3800]),
        )

    def get_item(self, item_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM work_items WHERE id=?", (item_id,)).fetchone()

    def review(self, item_id: int, expected: str, status: str, owner: int) -> bool:
        cursor = self.conn.execute(
            "UPDATE work_items SET status=?,reviewed_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND status=?", (status, item_id, expected),
        )
        if cursor.rowcount:
            self.conn.execute(
                "INSERT INTO audit(event_type,actor_user_id,item_id) VALUES(?,?,?)",
                ("item_" + status, owner, item_id),
            )
        return cursor.rowcount == 1

    def digest(self) -> str:
        counts = {
            row["status"]: row["amount"]
            for row in self.conn.execute(
                "SELECT status,COUNT(*) AS amount FROM work_items GROUP BY status"
            ).fetchall()
        }
        lines = [
            "Hi, Jack Ops — сводка",
            f"Ожидают проверки: {counts.get('pending', 0)}",
            f"Одобрены: {counts.get('approved', 0)}",
            f"Выполнены: {counts.get('done', 0)}",
            f"Отклонены: {counts.get('rejected', 0)}",
            "",
        ]
        items = self.conn.execute(
            "SELECT id,source_type,summary,priority,status FROM work_items "
            "WHERE status IN ('pending','approved') "
            "ORDER BY (priority='high') DESC,id DESC LIMIT 10"
        ).fetchall()
        for item in items:
            kind = "стратегия" if item["source_type"] == "strategy" else "операционка"
            lines.append(f"#{item['id']} [{kind}; {item['status']}; {item['priority']}]: {item['summary']}")
        if not items:
            lines.append("Активных пунктов пока нет.")
        return "\n".join(lines)[:3800]

    def pending_outgoing(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM outgoing WHERE sent_at IS NULL ORDER BY id LIMIT 20"
        ).fetchall()

    def sent(self, outgoing_id: int) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE outgoing SET sent_at=CURRENT_TIMESTAMP WHERE id=? AND sent_at IS NULL",
                (outgoing_id,),
            )


class OperationsAgent:
    def __init__(
        self, settings: Settings, store: Store,
        *, analyzer: Analyzer | None = None, strategy_analyzer: Analyzer | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.analyzer = analyzer or RuleAnalyzer()
        self.strategy_analyzer = strategy_analyzer or RuleAnalyzer()

    def process(self, update: dict[str, Any]) -> None:
        """Process a single Telegram update; duplicate update IDs are ignored."""
        update_id = update.get("update_id")
        if type(update_id) is not int:
            return
        message = update.get("message")
        if not isinstance(message, dict):
            with self.store.conn:
                self.store.record_update(update_id)
            return
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        if not isinstance(chat, dict) or not isinstance(sender, dict):
            return
        try:
            chat_id = int(chat["id"])
            sender_id = int(sender["id"])
            message_id = int(message["message_id"])
        except (KeyError, ValueError, TypeError):
            return
        if sender.get("is_bot"):
            return
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            return
        private_owner = (
            chat.get("type") == "private"
            and chat_id == self.settings.owner_user_id
            and sender_id == self.settings.owner_user_id
        )
        if not private_owner and chat_id not in self.settings.allowed_group_ids:
            return
        strategic = chat_id in self.settings.strategy_chat_ids
        source_type = "strategy" if strategic else (
            "dealer" if chat_id in self.settings.dealer_chat_ids else "operations"
        )
        finding = None
        if not private_owner:
            analyzer = self.strategy_analyzer if strategic else self.analyzer
            try:
                finding = analyzer.analyze(text, strategic=strategic)
            except Exception as exc:
                # Never turn AI failures into permissions to act.
                log.warning("Classification failed: %s", type(exc).__name__)
                finding = RuleAnalyzer().analyze(text, strategic=strategic)
        with self.store.conn:
            if not self.store.record_update(update_id):
                return
            if private_owner:
                self._owner_command(update_id, text)
            elif finding and finding.actionable and finding.summary:
                self.store.create_item(
                    update_id=update_id, chat_id=chat_id, message_id=message_id,
                    source_type=source_type, text=text, finding=finding,
                )

    def _owner_command(self, update_id: int, text: str) -> None:
        parts = text.strip().split(maxsplit=2)
        command = parts[0].split("@", 1)[0].lower()
        owner_id = self.settings.owner_user_id
        answer = "Неизвестная команда. /help"
        if command in {"/start", "/help"}:
            answer = (
                "Hi, Jack Ops (пилот).\n"
                "/digest — сводка и задачи\n"
                "/approve ID — подтвердить пункт\n"
                "/reject ID — отклонить\n"
                "/done ID — отметить выполнение\n"
                "/ask ID текст — отправить вопрос в исходный рабочий чат "
                "(только для одобренных пунктов и при включённой отправке).\n"
                "Рейтинги, закупки и оплаты не изменяются."
            )
        elif command in {"/digest", "/status", "/tasks"}:
            answer = self.store.digest()
        elif command in {"/approve", "/reject", "/done", "/ask"}:
            answer = self._owner_action(command, parts, update_id)
        if self.settings.sending_enabled:
            self.store.queue(f"owner-response:{update_id}", owner_id, answer)

    def _owner_action(self, command: str, parts: list[str], update_id: int) -> str:
        if len(parts) < 2 or not parts[1].isdigit():
            return "Укажи номер: например, /approve 12"
        item_id = int(parts[1])
        item = self.store.get_item(item_id)
        if not item:
            return "Пункт не найден."
        owner = self.settings.owner_user_id
        if command == "/approve":
            changed = self.store.review(item_id, "pending", "approved", owner)
            return "Пункт одобрен." if changed else "Одобрение невозможно в текущем статусе."
        if command == "/reject":
            changed = self.store.review(item_id, "pending", "rejected", owner)
            return "Пункт отклонён." if changed else "Отклонение невозможно в текущем статусе."
        if command == "/done":
            changed = self.store.review(item_id, "approved", "done", owner)
            return "Отмечено выполненным." if changed else "Сначала одобри пункт."
        # /ask is the *only* way the pilot sends a message into an employee group.
        if len(parts) < 3 or not parts[2].strip():
            return "Формат: /ask 12 Уточни, пожалуйста, время окончания игры."
        if not self.settings.sending_enabled:
            return "Отправка выключена. Сообщение не поставлено в очередь."
        if item["status"] != "approved":
            return "Сначала одобри пункт командой /approve ID."
        if item["source_chat_id"] not in self.settings.operations_chat_ids:
            return "Отправка в этот чат запрещена: стратегические и дилерские чаты только для наблюдения."
        question = parts[2].strip()
        self.store.queue(
            f"owner-ask:{update_id}", int(item["source_chat_id"]),
            f"🤖 Hi, Jack Ops: {question[:1000]}", int(item["source_message_id"]),
        )
        self.store.conn.execute(
            "INSERT INTO audit(event_type,actor_user_id,item_id) VALUES(?,?,?)",
            ("owner_requested_group_question", owner, item_id),
        )
        return "Вопрос поставлен в очередь отправки в операционный чат."
