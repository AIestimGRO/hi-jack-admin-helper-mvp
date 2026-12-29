"""Telegram-independent operation controls and persistent review queue.

No action in this module can update iiko, JACKSIDE, ratings, suppliers or payments.
Only the verified owner can approve work items and request a group reply.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .ai import Analyzer, Finding, RuleAnalyzer
from .manager import Manager
from .writing import WritingDesk
from .ui import OWNER_BUTTONS, OwnerComposer, board_markup, owner_menu, writing_markup
from .releases import ReleaseDesk
from .multichat import MultichatDesk, observation_text
from .private_profiles import load_private_profile
from .dialogue import DialogueDesk
from .staff_v14 import StaffDesk
from .stock_v22 import StockDesk
from .memory_v2 import MemoryDesk
from .media_v1 import MediaDesk
from .filedesk import FileDesk
from .developer import DeveloperDesk, recognizes as development_request, enabled as legacy_development_enabled
from .shift_checklist import ShiftChecklist
from .iiko_bridge import IikoDesk
from .jackside import JacksideDesk
from .jackclub.desk import ClubDesk
from .owner_control import OwnerControl, permitted_chats
from . import owner_capabilities
from .owner_intents import OwnerIntents
from .agent_runtime import MissionDesk
from .agent_models import enabled as agent_enabled

log = logging.getLogger(__name__)

_QUESTION_LIMIT_PER_TASK = 2
_QUESTION_LIMIT_PER_MOSCOW_DAY = 10
_UNSAFE_QUESTION = re.compile(
    r"https?://|(?:парол|пин.код|код\s+(?:доступа|из\s+смс|подтверждения)|"
    r"паспорт|реквизит|номер\s+карт|перевед[иь]|оплат[иь]|"
    r"(?:сделай|оформи|размести)\s+заказ|"
    r"(?:измени|исправь|перепиши|удали)\s+(?:рейтинг|данные|результат))",
    re.IGNORECASE,
)


def _safe_question(value: str) -> str:
    """Independent guardrail on a model-generated employee-facing question."""
    question = " ".join(value.strip().split())
    if not (12 <= len(question) <= 220) or "?" not in question:
        return ""
    if _UNSAFE_QUESTION.search(question) or any(ord(char) < 32 for char in question):
        return ""
    return question


def _moscow_day_start_utc() -> str:
    now = datetime.now(ZoneInfo("Europe/Moscow"))
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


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
    staff_chat_ids: frozenset[int] = frozenset()
    channel_chat_ids: frozenset[int] = frozenset()
    comments_chat_ids: frozenset[int] = frozenset()
    multichat_enabled: bool = False
    database_path: Path = Path("data/hj-ops-agent.sqlite")
    sending_enabled: bool = False
    ai_enabled: bool = False
    strategy_ai_enabled: bool = False
    model: str = "gpt-6.2-sol"
    ai_base_url: str = ""
    auto_questions_enabled: bool = False
    auto_question_chat_ids: frozenset[int] = frozenset()
    management_enabled: bool = False
    routine_chat_ids: frozenset[int] = frozenset()
    writing_enabled: bool = False
    updates_enabled: bool = False
    channel_profile_path: Path | None = None
    leadership_profile_path: Path | None = None
    dialogue_enabled: bool = False
    dialogue_chat_ids: frozenset[int] = frozenset()
    task_suggestions_enabled: bool = False
    task_suggestion_chat_ids: frozenset[int] = frozenset()
    task_approver_user_ids: frozenset[int] = frozenset()
    bot_username: str = "HJackAI_bot"

    def __post_init__(self) -> None:
        if self.owner_user_id <= 0:
            raise ValueError("An explicit positive owner Telegram user ID is required")
        if not self.operations_chat_ids:
            raise ValueError("At least one operations chat ID must be configured")
        sets = (self.operations_chat_ids, self.strategy_chat_ids, self.dealer_chat_ids,
                self.staff_chat_ids, self.channel_chat_ids, self.comments_chat_ids)
        if any(sets[i] & sets[j] for i in range(len(sets)) for j in range(i + 1, len(sets))):
            raise ValueError("Chat role IDs must not overlap")
        if self.owner_user_id in self.allowed_group_ids:
            raise ValueError("The owner user ID must not be used as a group ID")
        if not self.auto_question_chat_ids <= self.operations_chat_ids:
            raise ValueError("Auto-question chat IDs must be a subset of operations chat IDs")
        if self.auto_questions_enabled and not self.auto_question_chat_ids:
            raise ValueError("Auto-questions require an explicit test-chat allowlist")
        if not self.routine_chat_ids <= self.operations_chat_ids:
            raise ValueError("Routine chat IDs must be a subset of operations chat IDs")
        internal = (self.operations_chat_ids | self.strategy_chat_ids
                    | self.staff_chat_ids | self.dealer_chat_ids)
        if not self.dialogue_chat_ids <= internal:
            raise ValueError("Dialogue IDs must be internal group IDs, never channel/comments")
        if self.dialogue_enabled and not self.dialogue_chat_ids:
            raise ValueError("Dialogue requires explicit internal chat allowlist")
        if self.dialogue_enabled and not self.multichat_enabled:
            raise ValueError("Dialogue requires R1.3 multichat to be enabled")
        if not self.task_suggestion_chat_ids <= self.operations_chat_ids:
            raise ValueError("Task proposal chat IDs must be STAFF/operations only")
        if self.task_suggestions_enabled and not self.task_suggestion_chat_ids:
            raise ValueError("Task proposals require explicit STAFF allowlist")
        if self.task_suggestions_enabled and (not self.multichat_enabled or not self.management_enabled):
            raise ValueError("Task proposals require multichat and management")
        if any(user_id <= 0 for user_id in self.task_approver_user_ids):
            raise ValueError("Task approvers must be positive numeric Telegram user IDs")
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", self.bot_username.lstrip("@")):
            raise ValueError("An exact bot username is required for reply routing")

    @property
    def allowed_group_ids(self) -> frozenset[int]:
        old_roles = self.operations_chat_ids | self.strategy_chat_ids | self.dealer_chat_ids
        if not self.multichat_enabled:
            return old_roles
        return old_roles | self.staff_chat_ids | self.channel_chat_ids | self.comments_chat_ids

    def source_role(self, chat_id: int, chat_type: str) -> str | None:
        """Assign a source role only after checking both ID and Telegram chat type."""
        if chat_type not in {"group", "supergroup", "channel"}:
            return None
        if chat_type == "channel":
            return "channel" if self.multichat_enabled and chat_id in self.channel_chat_ids else None
        for role, ids in (("operations", self.operations_chat_ids),
                          ("strategy", self.strategy_chat_ids), ("dealer", self.dealer_chat_ids)):
            if chat_id in ids:
                return role
        if self.multichat_enabled:
            if chat_id in self.staff_chat_ids:
                return "staff"
            if chat_id in self.comments_chat_ids:
                return "comments"
        return None

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            owner_user_id=int(os.environ.get("HJOPS_OWNER_USER_ID", "0")),
            operations_chat_ids=_ids(os.environ.get("HJOPS_OPERATIONS_CHAT_IDS", "")),
            strategy_chat_ids=_ids(os.environ.get("HJOPS_STRATEGY_CHAT_IDS", "")),
            dealer_chat_ids=_ids(os.environ.get("HJOPS_DEALER_CHAT_IDS", "")),
            staff_chat_ids=_ids(os.environ.get("HJOPS_STAFF_CHAT_IDS", "")),
            channel_chat_ids=_ids(os.environ.get("HJOPS_CHANNEL_IDS", "")),
            comments_chat_ids=_ids(os.environ.get("HJOPS_COMMENTS_CHAT_IDS", "")),
            multichat_enabled=_enabled(os.environ.get("HJOPS_MULTICHAT_ENABLED", "false")),
            database_path=Path(os.environ.get("HJOPS_DATABASE_PATH", "data/hj-ops-agent.sqlite")),
            sending_enabled=_enabled(os.environ.get("HJOPS_SENDING_ENABLED", "false")),
            ai_enabled=_enabled(os.environ.get("HJOPS_AI_ENABLED", "false")),
            strategy_ai_enabled=_enabled(os.environ.get("HJOPS_STRATEGY_AI_ENABLED", "false")),
            model=os.environ.get("HJOPS_MODEL", "gpt-6.2-sol"),
            ai_base_url=os.environ.get("HJOPS_AI_BASE_URL", "").strip(),
            auto_questions_enabled=_enabled(os.environ.get("HJOPS_AUTO_QUESTIONS_ENABLED", "false")),
            auto_question_chat_ids=_ids(os.environ.get("HJOPS_AUTO_QUESTION_CHAT_IDS", "")),
            management_enabled=_enabled(os.environ.get("HJOPS_MANAGEMENT_ENABLED", "false")),
            routine_chat_ids=_ids(os.environ.get("HJOPS_ROUTINE_CHAT_IDS", "")),
            writing_enabled=_enabled(os.environ.get("HJOPS_WRITING_ENABLED", "false")),
            updates_enabled=_enabled(os.environ.get("HJOPS_UPDATES_ENABLED", "false")),
            channel_profile_path=(Path(os.environ["HJOPS_CHANNEL_PROFILE_PATH"])
                                  if os.environ.get("HJOPS_CHANNEL_PROFILE_PATH") else None),
            leadership_profile_path=(Path(os.environ["HJOPS_LEADERSHIP_PROFILE_PATH"])
                                     if os.environ.get("HJOPS_LEADERSHIP_PROFILE_PATH") else None),
            dialogue_enabled=_enabled(os.environ.get("HJOPS_DIALOGUE_ENABLED", "false")),
            dialogue_chat_ids=_ids(os.environ.get("HJOPS_DIALOGUE_CHAT_IDS", "")),
            task_suggestions_enabled=_enabled(os.environ.get("HJOPS_TASK_SUGGESTIONS_ENABLED", "false")),
            task_suggestion_chat_ids=_ids(os.environ.get("HJOPS_TASK_SUGGESTION_CHAT_IDS", "")),
            task_approver_user_ids=_ids(os.environ.get("HJOPS_TASK_APPROVER_IDS", "")),
            bot_username=os.environ.get("HJOPS_EXPECTED_BOT_USERNAME", "HJackAI_bot").lstrip("@"),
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
            CREATE TABLE IF NOT EXISTS auto_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id INTEGER NOT NULL REFERENCES work_items(id),
                outgoing_id INTEGER NOT NULL UNIQUE REFERENCES outgoing(id),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                answered_update_id INTEGER UNIQUE,
                answered_by_user_id INTEGER,
                answer_text TEXT,
                answered_at TEXT
            );
            CREATE TABLE IF NOT EXISTS auto_question_replies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                question_id INTEGER NOT NULL REFERENCES auto_questions(id),
                update_id INTEGER NOT NULL UNIQUE,
                sender_user_id INTEGER NOT NULL,
                answer_text TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        # Non-destructive migration of the existing pilot SQLite database.
        outgoing_cols = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(outgoing)")
        }
        if "sent_message_id" not in outgoing_cols:
            self.conn.execute("ALTER TABLE outgoing ADD COLUMN sent_message_id INTEGER")
        if "reply_markup_json" not in outgoing_cols:
            self.conn.execute("ALTER TABLE outgoing ADD COLUMN reply_markup_json TEXT")
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_auto_questions_item ON auto_questions(item_id)"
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

    def queue(self, key: str, chat_id: int, text: str, reply_to: int | None = None,
              *, markup: dict | None = None) -> int:
        self.conn.execute(
            "INSERT OR IGNORE INTO outgoing"
            "(event_key,target_chat_id,reply_message_id,text,reply_markup_json) "
            "VALUES(?,?,?,?,?)",
            (key, chat_id, reply_to, text[:3800],
             json.dumps(markup, ensure_ascii=False) if markup else None),
        )
        return int(self.conn.execute(
            "SELECT id FROM outgoing WHERE event_key=?", (key,)
        ).fetchone()[0])

    def queue_auto_question(self, item_id: int, question: str, *, reply_to: int) -> bool:
        """Reserve capacity before send, including unsent messages; always idempotent."""
        item = self.get_item(item_id)
        if item is None or item["source_type"] != "operations":
            return False
        count = self.conn.execute(
            "SELECT COUNT(*) FROM auto_questions WHERE item_id=?", (item_id,)
        ).fetchone()[0]
        if count >= _QUESTION_LIMIT_PER_TASK:
            return False
        day_count = self.conn.execute(
            "SELECT COUNT(*) FROM auto_questions WHERE created_at>=?",
            (_moscow_day_start_utc(),),
        ).fetchone()[0]
        if day_count >= _QUESTION_LIMIT_PER_MOSCOW_DAY:
            return False
        outgoing_id = self.queue(
            f"auto-clarify:{item_id}:{count + 1}", int(item["source_chat_id"]),
            f"🤖 Hi, Jack Ops · задача #{item_id}: {question}", reply_to,
        )
        self.conn.execute(
            "INSERT OR IGNORE INTO auto_questions(item_id,outgoing_id) VALUES(?,?)",
            (item_id, outgoing_id),
        )
        self.conn.execute(
            "INSERT INTO audit(event_type,item_id) VALUES('auto_question_queued',?)",
            (item_id,),
        )
        return True

    def find_question_by_reply(self, chat_id: int, message_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT q.id AS question_id,q.item_id,q.answered_at,o.text AS question_text,"
            "w.summary AS item_summary, w.source_message_id "
            "FROM auto_questions q JOIN outgoing o ON o.id=q.outgoing_id "
            "JOIN work_items w ON w.id=q.item_id "
            "WHERE o.target_chat_id=? AND o.sent_message_id=?",
            (chat_id, message_id),
        ).fetchone()

    def record_answer(self, question_id: int, update_id: int, sender_id: int, text: str) -> bool:
        new_reply = self.conn.execute(
            "INSERT OR IGNORE INTO auto_question_replies"
            "(question_id,update_id,sender_user_id,answer_text) VALUES(?,?,?,?)",
            (question_id, update_id, sender_id, text[:2000]),
        )
        if not new_reply.rowcount:
            return False
        self.conn.execute(
            "UPDATE auto_questions SET answered_update_id=?,answered_by_user_id=?,"
            "answer_text=?,answered_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND answered_at IS NULL",
            (update_id, sender_id, text[:2000], question_id),
        )
        self.conn.execute(
            "INSERT INTO audit(event_type,actor_user_id,item_id) "
            "SELECT 'auto_question_answered',?,item_id FROM auto_questions WHERE id=?",
            (sender_id, question_id),
        )
        return True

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
            "WHERE status='approved' "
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

    def sent(self, outgoing_id: int, message_id: int | None = None) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE outgoing SET sent_at=CURRENT_TIMESTAMP,sent_message_id=? "
                "WHERE id=? AND sent_at IS NULL",
                (message_id, outgoing_id),
            )


class OperationsAgent:
    def __init__(
        self, settings: Settings, store: Store,
        *, analyzer: Analyzer | None = None, strategy_analyzer: Analyzer | None = None,
        dialogue_analyzer: object | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.analyzer = analyzer or RuleAnalyzer()
        self.strategy_analyzer = strategy_analyzer or RuleAnalyzer()
        self.dialogue_analyzer = dialogue_analyzer
        self.manager = Manager(settings, store)
        self.writing = WritingDesk(settings, store, self.analyzer)
        self.releases = ReleaseDesk(settings, store)
        self.composer = OwnerComposer(store)
        self.multichat = MultichatDesk(settings, store)
        self.dialogue = DialogueDesk(settings, store)
        self.iiko = IikoDesk(settings, store)
        self.jackside = JacksideDesk(settings, store)
        self.jackclub = ClubDesk(settings, store, dialogue_analyzer or self.analyzer)
        self.owner_control = OwnerControl(settings, store)
        self.owner_intents = OwnerIntents(settings, store)
        self.missions = MissionDesk(settings, store)
        self.staff_v14 = StaffDesk(settings, store, self.manager, dialogue_analyzer or self.analyzer)
        self.staff_v14.inventory = self.iiko.inventory
        from .ai import OpenAIAnalyzer
        for candidate in (self.dialogue_analyzer,self.analyzer):
            if isinstance(candidate,OpenAIAnalyzer):
                self.iiko.inventory.extractor=candidate.extract_inventory
                break
        self.dialogue.staff = self.staff_v14
        self.stock_v22 = StockDesk(settings, store, self.iiko, self.staff_v14)
        self.memory_v2 = MemoryDesk(settings, store)
        self.dialogue.memory = self.memory_v2
        self.media_v1 = MediaDesk(settings, store, dialogue_analyzer or self.analyzer)
        self.files = FileDesk(settings, store, dialogue_analyzer or self.analyzer)
        self.developer = DeveloperDesk(settings, store)
        self.shift_checklist = ShiftChecklist(settings, store, self.staff_v14, self.stock_v22)
        if os.getenv("HJOPS_FOUNDATION_ENABLED")=="true":
            from .foundation_runtime import install
            from .memory_journal import install as install_memory
            with self.store.conn:
                install(self.store.conn)
                install_memory(self.store.conn)
        leadership = load_private_profile(
            settings.leadership_profile_path, frozenset({"context"})
        )
        for dialogue_target in (self.strategy_analyzer, self.dialogue_analyzer):
            set_leadership = getattr(dialogue_target, "set_leadership_context", None)
            if leadership and callable(set_leadership):
                set_leadership(str(leadership["context"]))

    def process(self, update: dict[str, Any]) -> None:
        """Budget policy follows the authenticated Telegram envelope, not text."""
        from . import api_budget
        message=update.get("message")
        message=message if isinstance(message,dict) else {}
        chat=message.get("chat")
        chat=chat if isinstance(chat,dict) else {}
        actor=message.get("from")
        actor=actor if isinstance(actor,dict) else {}
        owner_private=(bool(message) and isinstance(message.get("chat"),dict) and isinstance(message.get("from"),dict) and owner_capabilities.authenticated(self.settings,message))
        with api_budget.request_scope(owner_private=owner_private) as budget:
            try:
                self._process_update(update)
            finally:
                # The existing classifiers/dialogue can catch BudgetExceeded.
                # The trusted scope retains the exact denial without conflating
                # provider outages, bad configuration and budget exhaustion.
                reason=budget["denial"]
                if reason in ("daily","monthly") and not owner_private and self.settings.sending_enabled and chat.get("type") in ("group","supergroup") and type(chat.get("id")) is int and type(actor.get("id")) is int and not actor.get("is_bot") and not message.get("sender_chat"):
                    cid=chat["id"]
                    role=self.settings.source_role(cid,chat["type"])
                    if role in ("operations","staff","strategy","dealer"):
                        from .operational_context import local_now
                        day=local_now().date().isoformat()
                        with self.store.conn:
                            self.store.queue(f"api-budget-notice:{reason}:{cid}:{day}",cid,api_budget.denial_text(reason))
    def _process_update(self, update: dict[str, Any]) -> None:
        """Process a single Telegram update; duplicate update IDs are ignored."""
        update_id = update.get("update_id")
        if type(update_id) is not int:
            return
        if isinstance(update.get("callback_query"), dict):
            self._process_callback(update_id, update["callback_query"])
            return
        event_type = next((name for name in (
            "message", "edited_message", "channel_post", "edited_channel_post"
        ) if isinstance(update.get(name), dict)), "")
        message = update.get(event_type)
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
            message_id = int(message["message_id"])
        except (KeyError, ValueError, TypeError):
            return
        role = self.settings.source_role(chat_id, str(chat.get("type", "")))
        is_channel_event = event_type in {"channel_post", "edited_channel_post"}
        if is_channel_event != (role == "channel"):
            return
        if sender.get("is_bot"):
            return
        # Telegram's auto-forwarded discussion root can have sender_chat and
        # no human `from`; only recognize this special case in comments.
        is_mirror = (role == "comments" and message.get("is_automatic_forward") is True
                     and isinstance(message.get("sender_chat"), dict)
                     and message["sender_chat"].get("type") == "channel")
        sender_id = (sender.get("id", 0) if is_channel_event or is_mirror
                     else sender.get("id"))
        if type(sender_id) is not int:
            return
        raw_text = message.get("text") or message.get("caption") or ""
        text = raw_text if isinstance(raw_text, str) else ""
        # Explicit test commands must never enter live learning, tasks, or
        # operational routing. Test behavior is exercised on isolated fixtures.
        from .operational_context import is_test_source
        if is_test_source(text) and (role is not None or
                (chat_id==self.settings.owner_user_id and sender_id==chat_id)):
            with self.store.conn:
                self.store.record_update(update_id)
            return
        private_owner = (
            chat.get("type") == "private"
            and chat_id == self.settings.owner_user_id
            and sender_id == self.settings.owner_user_id
        )
        if event_type == "message" and private_owner:
            forward = message.get("forward_origin") or {}
            forward_chat = forward.get("chat") or {}
            if (isinstance(forward, dict) and forward.get("type") == "channel"
                    and isinstance(forward_chat, dict) and type(forward_chat.get("id")) is int):
                with self.store.conn:
                    if self.store.record_update(update_id) and self.settings.sending_enabled:
                        self.store.queue(f"owner-channel-id:{update_id}", sender_id,
                                         f"ID пересланного канала: {forward_chat['id']}")
                return
            if permitted_chats(self.settings) and any(message.get(k) for k in ("forward_origin","forward_from","forward_from_chat","is_automatic_forward")):
                with self.store.conn:
                    if self.store.record_update(update_id):
                        self.owner_control.capture_forward(update_id,message)
                return
        if (event_type == "message" and chat.get("type") in {"group", "supergroup"}
                and sender_id == self.settings.owner_user_id
                and text.strip().split("@", 1)[0].strip().lower() == "/chatid"):
            with self.store.conn:
                if self.store.record_update(update_id) and self.settings.sending_enabled:
                    self.store.queue(f"owner-chat-id:{update_id}", sender_id,
                                     f"ID чата: {chat_id}. Добавь его в список нужной роли на VPS.")
            return
        # A narrow report-bound confirmation must precede general AI intent routing.
        if event_type=="message":
            with self.store.conn:
                from .jackclub import resolution_dialogue,report_facts
                # Preserve a complete, unambiguous existing operation without
                # paying for interpretation merely because it replies to Excel.
                from .jackclub.finish_order import parse_intent
                exact_order=parse_intent(text)
                if exact_order and exact_order[-1]!="ambiguous" and self.jackclub.handle_finish_order(update_id,message,chat_id,sender_id,text):
                    return
                if report_facts.capture(self.jackclub,update_id,message,chat_id,sender_id,text):
                    return
                # The goal-driven mission planner owns new natural-language
                # owner clarifications when enabled. The old recognizer may
                # finish a previously issued legacy draft, never intercept a
                # new free-form request merely because it contains a keyword.
                semantic_owner=(private_owner and agent_enabled() and owner_capabilities.authenticated(self.settings,message)
                                and text.strip() and not text.startswith("/"))
                legacy_draft=False
                if semantic_owner:
                    from .owner_report_context import receipt as report_receipt
                    anchor=report_receipt(self.store.conn,sender_id,message,implicit=True)
                    legacy_draft=bool(anchor and resolution_dialogue.ANCHOR.fullmatch(anchor["event_key"]))
                if (not semantic_owner or legacy_draft) and resolution_dialogue.handle(self.jackclub,update_id,message,chat_id,sender_id,text):
                    return
                if self.jackclub.handle_finish_order(update_id,message,chat_id,sender_id,text):
                    return
                # A session statement alone no longer authorizes discarding a later Entry.
                # Other phrasing is handled by the typed resolution tools, not legacy implicit overlays.
        # Normalize only an authenticated owner's own message; never forwarded
        # instructions, group messages, or synthetic Telegram identities.
        if event_type=="message" and private_owner and owner_capabilities.authenticated(self.settings,message):
            composing=not text.startswith("/") and self.store.conn.execute(
                "SELECT 1 FROM owner_composer WHERE owner_id=? AND created_at>=datetime('now','-30 minutes')",(sender_id,)).fetchone()
            from . import knowledge_review, owner_report_context
            if not composing and knowledge_review.handle(self.multichat, update_id, message, text, self.analyzer):
                return
            if not composing and not development_request(text) and owner_report_context.handle(self,update_id,message,text): return
            if not composing:
                from .owner_telegram_reads import accept as owner_read
                if owner_read(self, update_id, message): return
            if agent_enabled() and not composing and not development_request(text):
                from .agent_documents import capture
                if capture(self,update_id,message,text): return
                from .agent_media import text_apply
                if text_apply(self.missions,self.media_v1,update_id,text,message): return
                from . import agent_workflows
                if agent_workflows.enabled() and re.fullmatch(r"/intent_default(?:\s+(?:ask|rating|finance|both))?",text.strip()):
                    parts=text.strip().split()
                    with self.store.conn:
                        if self.store.record_update(update_id):
                            mode=self.missions.intent_preference(parts[1] if len(parts)==2 else None)
                            self.store.queue(f"agent-intent-default:{update_id}",sender_id,"Неоднозначные итоги вчерашнего турнира: "+mode+". /intent_default ask|rating|finance|both. Настройка не разрешает запись или импорт рейтинга.")
                    return
                if text.strip() in ("/workflow_stats","Статистика автоматизации","статистика автоматизации"):
                    with self.store.conn:
                        if self.store.record_update(update_id):
                            self.store.queue(f"agent-workflow-stats:{update_id}",sender_id,self.missions.workflow_stats())
                    return
                if text.strip() in ("/missions","Покажи мои миссии","покажи мои миссии"):
                    with self.store.conn:
                        if self.store.record_update(update_id):
                            self.store.queue(f"agent-missions:{update_id}",sender_id,self.missions.list())
                    return
                if self.missions.followup(update_id,text,message): return
            if not composing and not development_request(text):
                handled,confirmed=self.owner_intents.followup(update_id,text,message)
                if handled:
                    if confirmed: self._execute_owner_intent(update_id,confirmed,message)
                    return
            # Native commands, media, explicit legacy approvals and the
            # emergency developer controls remain independent.
            if (agent_enabled() and not composing and text.strip() and not text.startswith("/")
                    and not development_request(text)
                    and not any(message.get(k) for k in ("photo","document","voice","video","audio","animation","sticker"))
                    and not text.casefold().startswith("джек, расписание:")
                    and (not (message.get("reply_to_message") or {}).get("document")
                         or owner_report_context.receipt(self.store.conn,sender_id,message) is not None)
                    and (not (message.get("reply_to_message") or {}).get("photo")
                         or owner_report_context.receipt(self.store.conn,sender_id,message) is not None)
                    and text not in OWNER_BUTTONS):
                from . import agent_workflows
                if agent_workflows.enabled() and not message.get("reply_to_message"):
                    command=agent_workflows.native_command(text)
                    if command and owner_capabilities.dispatch(self,update_id,message,command):
                        with self.store.conn:
                            agent_workflows.native_record(self.store.conn,update_id,command,datetime.now(timezone.utc).timestamp())
                        return
                if self.missions.create(update_id,text,message): return
            resolved=None if composing else owner_capabilities.resolve(text)
            if resolved in ("/capabilities","/owner_unknown"):
                with self.store.conn:
                    if self.store.record_update(update_id):
                        answer=owner_capabilities.catalog(legacy_development=legacy_development_enabled(),legacy_updates=self.settings.updates_enabled) if resolved=="/capabilities" else "Не удалось однозначно определить действие. /capabilities — доступные команды. Ничего не выполнено."
                        self.store.queue(f"owner-response:{update_id}",sender_id,answer)
                return
            if resolved is not None:
                text=resolved
                # Preserve real envelope and attachments, only normalize the
                # command text consumed by the existing handlers.
                message=dict(message)
                message["text"]=text
            if text.startswith("/owner_intent "):
                with self.store.conn:
                    if self.store.record_update(update_id):
                        self.owner_intents.enqueue(update_id,text,message)
                return
            if owner_capabilities.dispatch(self,update_id,message,text): return
        if development_request(text):
            # A development command never becomes a staff task or a document instruction.
            if event_type=="message" and private_owner and self.settings.sending_enabled:
                with self.store.conn:
                    if self.store.record_update(update_id):
                        answer=self.developer.command(text,update_id,message=message)
                        if answer: self.store.queue(f"owner-response:{update_id}",sender_id,answer)
            return
        from . import group_workflows
        group_kind=None;group_direct=None;staff_text=text;related_tasks=[];contextual=False
        if event_type == "message" and not message.get("sender_chat"):
            with self.store.conn:
                if role in {"operations","strategy","staff","dealer"} and not self.store.conn.execute(
                        "SELECT 1 FROM processed_updates WHERE update_id=?", (update_id,)).fetchone():
                    self.memory_v2.observe(chat_id, role, message)
                    if chat_id in permitted_chats(self.settings):
                        self.multichat.record(message, role, update_id)
                if role in {"operations","staff"} and group_workflows.authorized(self,message,chat_id,sender_id):
                    staff_text,group_direct,group_kind=group_workflows.split_request(self,text)
                    if group_kind and not staff_text:
                        if self.store.record_update(update_id):
                            group_workflows.publish_read(self,update_id,message,chat_id,sender_id,group_kind,group_direct)
                        return
                    if group_workflows.followup(self,update_id,message,chat_id,sender_id,staff_text):
                        if group_kind:
                            amendment=self.store.conn.execute("SELECT item_id FROM task_amendments WHERE id=?",(update_id,)).fetchone()
                            group_workflows.publish_read(self,update_id,message,chat_id,sender_id,group_kind,group_direct,amendment[0] if amendment else None)
                        return
                    related_tasks=group_workflows.model_context(self,message,chat_id,sender_id,staff_text)
                if self.jackclub.handle(update_id, message, role, chat_id, sender_id, text, private_owner):
                    return
                if self.shift_checklist.handle(update_id, message, chat_id, sender_id, text):
                    return
                if self.stock_v22.handle(update_id, message, chat_id, sender_id, text):
                    return
                if self.iiko.preference(update_id, message, role, chat_id, sender_id, text, private_owner):
                    return
                if self.files.handle(update_id, message, role, chat_id, sender_id, text, private_owner):
                    return
                if self.staff_v14.handle(update_id, message, role, chat_id, sender_id, text):
                    return
                if self.media_v1.handle(update_id, message, role, chat_id, sender_id, text, private_owner):
                    return
            if (role == "operations" and not related_tasks and not group_direct
                    and self.staff_v14.ask_unclear_shift(update_id,message,chat_id,sender_id,text)):
                return
        if not private_owner and role is None:
            return
        if not text.strip():
            return
        if event_type in {"edited_message", "edited_channel_post"}:
            if not private_owner and self.settings.multichat_enabled:
                with self.store.conn:
                    if self.store.record_update(update_id):
                        observation_id = self.multichat.record(message, role, update_id, edited=True)
                        if role == "comments" and not message.get("is_automatic_forward"):
                            self.multichat.capture_feedback(observation_id, observation_text(text), self.analyzer)
            return
        if not private_owner and chat_id in self.settings.operations_chat_ids:
            word = text.strip().split(maxsplit=2)
            command = word[0].split("@", 1)[0].lower()
            if command in {"/report", "/shift"}:
                with self.store.conn:
                    if self.store.record_update(update_id):
                        if self.settings.multichat_enabled:
                            self.multichat.record(message, role, update_id)
                        self.manager.staff_command(command, word, update_id, chat_id, sender_id)
                return
        if not private_owner and chat_id in self.settings.operations_chat_ids:
            reply = message.get("reply_to_message")
            if isinstance(reply, dict) and type(reply.get("message_id")) is int:
                original_question = self.store.find_question_by_reply(
                    chat_id, reply["message_id"]
                )
                if original_question is not None:
                    self._staff_answer(update_id, sender_id, text, original_question, chat_id, message_id)
                    return
        if not private_owner and self.settings.multichat_enabled:
            with self.store.conn:
                if not self.store.record_update(update_id):
                    return
                observation_id = self.multichat.record(message, role, update_id)
                if role == "comments" and not message.get("is_automatic_forward"):
                    self.multichat.capture_feedback(observation_id, observation_text(text), self.analyzer)
            if role in {"comments", "channel"} or message.get("is_automatic_forward"):
                return
        strategic = role == "strategy"
        source_type = role or "operations"
        finding = None
        if not private_owner:
            # Do not spend a model call classifying every ordinary group message.
            # Only explicit work language, a high-signal incident, or an
            # anchored task reply needs classification. Direct JACK mentions
            # use the dialogue path when that chat is enabled; otherwise retain
            # the existing classifier path without inventing a second dialogue.
            from .task_admission import explicit_action,incident_signal
            direct_jack=self.dialogue._direct(staff_text,message)
            dialogue_here=(self.settings.dialogue_enabled and chat_id in self.settings.dialogue_chat_ids)
            work_signal=explicit_action(staff_text) or (incident_signal(staff_text) and not direct_jack)
            should_classify = bool(contextual or (direct_jack and not dialogue_here) or (
                role in {"operations","staff","dealer"} and work_signal
            ))
            if should_classify:
                analyzer = self.strategy_analyzer if strategic else self.analyzer
                try:
                    set_role = getattr(analyzer, "set_source_role", None)
                    if callable(set_role):
                        set_role(role)
                    if self.settings.management_enabled:
                        set_context = getattr(analyzer, "set_context", None)
                        if callable(set_context):
                            set_context(self.manager.knowledge_context())
                    classify=getattr(analyzer,"analyze_with_tasks",None)
                    contextual=bool(related_tasks and callable(classify))
                    finding=classify(staff_text,related_tasks,strategic=strategic) if contextual else analyzer.analyze(staff_text,strategic=strategic)
                except Exception as exc:
                    # Never turn AI failures into permissions to act.
                    log.warning("Classification failed: %s", type(exc).__name__)
                    finding = Finding(False,"",relation="ambiguous") if contextual else RuleAnalyzer().analyze(staff_text, strategic=strategic)
        with self.store.conn:
            if (private_owner or not self.settings.multichat_enabled) and not self.store.record_update(update_id):
                return
            proposed_task = False
            item_id = None
            if contextual and (not finding or finding.relation not in ("new","none")):
                selected=finding.related_task_id if finding and finding.relation=="amendment" and finding.related_task_id in {t["id"] for t in related_tasks} else 0
                group_workflows.followup(self,update_id,message,chat_id,sender_id,staff_text,suggested_id=selected,recorded=True)
                if group_kind:
                    amendment=self.store.conn.execute("SELECT item_id FROM task_amendments WHERE id=?",(update_id,)).fetchone()
                    group_workflows.publish_read(self,update_id,message,chat_id,sender_id,group_kind,group_direct,amendment[0] if amendment else None)
                elif group_direct:
                    self.store.queue(f"group-unresolved:{update_id}",chat_id,"Самостоятельное действие JACK не подтверждено; если оно требуется отдельно от уточнения, сформулируй его отдельным запросом.",reply_to=message_id)
                return
            if contextual and finding and finding.relation=="none":finding=None
            if private_owner:
                self._owner_command(update_id, text, message=message)
            elif finding and finding.actionable and finding.summary and self._admit_group_work(role,chat_id,staff_text,finding) and (
                not self.settings.multichat_enabled or self.store.conn.execute(
                    "SELECT COUNT(*) FROM work_items WHERE update_id=?", (update_id,)
                ).fetchone()[0] == 0
            ):
                item_id = self.store.create_item(
                    update_id=update_id, chat_id=chat_id, message_id=message_id,
                    source_type=source_type, text=text, finding=finding,
                )
                if source_type in {"operations","staff"} and chat_id in self.settings.task_suggestion_chat_ids | self.settings.staff_chat_ids:
                    self.staff_v14.remember_origin(item_id, chat_id, sender_id if sender_id>0 and not message.get("sender_chat") else None)
                self.manager.capture(item_id, finding, text)
                proposed_task = self.dialogue.suggest(
                    item_id=item_id, role=source_type, chat_id=chat_id,
                    message_id=message_id, text=staff_text, finding=finding,
                )
                from .staff_v14 import compact
                if self._may_auto_question(chat_id) and not (compact() and proposed_task and self.staff_v14.active()):
                    question = _safe_question(finding.clarification_question)
                    if question:
                        self.store.queue_auto_question(item_id, question, reply_to=message_id)
            if group_kind:
                group_workflows.publish_read(self,update_id,message,chat_id,sender_id,group_kind,group_direct,item_id)
            elif proposed_task and group_direct:
                # The task does not discharge a separate direct request to JACK.
                # Until a tool is registered for the second clause, acknowledge
                # explicitly rather than imply execution or invent tool results.
                self.store.queue(f"group-unresolved:{update_id}",chat_id,"Поручение сотруднику выделено отдельно. Обращение к JACK также замечено, но самостоятельный сценарий для него не распознан. Действие JACK не выполнено; уточни его отдельным запросом.",reply_to=message_id)
            elif not private_owner and not proposed_task:
                dialogue_model = (self.dialogue_analyzer if self.dialogue_analyzer is not None
                                  else self.strategy_analyzer if strategic else self.analyzer)
                if (self.settings.management_enabled and self.settings.dialogue_enabled
                        and self.settings.sending_enabled
                        and chat_id in self.settings.dialogue_chat_ids):
                    set_context = getattr(dialogue_model, "set_context", None)
                    if callable(set_context):
                        set_context(self.manager.knowledge_context())
                self.dialogue.respond(update_id=update_id, role=source_type, chat_id=chat_id,
                                      message_id=message_id, message=message, text=text,
                                      analyzer=dialogue_model)

    def _admit_group_work(self,role,chat_id,text,finding):
        from .task_admission import admit_group
        return admit_group(self.settings,role,chat_id,text,finding)

    def _execute_owner_intent(self,update_id,confirmed,message):
        i,command,original_message_id=confirmed
        envelope={"from":message["from"],"chat":message["chat"],"message_id":original_message_id,"text":command}
        ok=False
        try:
            ok=owner_capabilities.dispatch(self,update_id,envelope,command)
        except Exception as exc:
            log.warning("Owner intent dispatch failed: %s",type(exc).__name__)
        finally:
            self.owner_intents.finish(i,ok)

    def _process_callback(self, update_id: int, callback: dict[str, Any]) -> None:
        """Never act on an inline callback without independently checking its sender."""
        source = callback.get("from") or {}
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        if not isinstance(source, dict) or not isinstance(chat, dict):
            return
        data = callback.get("data")
        if isinstance(data, str) and data.startswith("jread:"):
            from .owner_telegram_link import decide
            decide(self.settings,self.store,update_id,callback)
            return
        if isinstance(data, str) and data.startswith("kl8:"):
            from .knowledge_review import callback as knowledge_callback
            knowledge_callback(self.multichat, update_id, callback)
            return
        if isinstance(data,str) and data.startswith("agvoice:"):
            from .agent_media import callback as voice_callback
            voice_callback(self.missions,self.media_v1,update_id,callback)
            return
        if isinstance(data,str) and data.startswith("g62:"):
            from . import group_workflows
            group_workflows.callback(self,update_id,callback)
            return
        if isinstance(data,str) and data.startswith("ag6:"):
            self.missions.callback(update_id,callback)
            return
        if isinstance(data,str) and data.startswith("oc2:"):
            confirmed=self.owner_intents.decide(callback)
            if confirmed: self._execute_owner_intent(update_id,confirmed,{"from":source,"chat":chat})
            return
        if isinstance(data, str) and data.startswith("jc:"):
            with self.store.conn:
                self.jackclub.callback(update_id, callback)
            return
        if isinstance(data, str) and data.startswith("rshift:"):
            with self.store.conn:
                self.shift_checklist.callback(update_id, callback)
            return
        if isinstance(data, str) and data.startswith("r22:"):
            with self.store.conn:
                self.stock_v22.callback(update_id, callback)
            return
        if isinstance(data, str) and data.startswith("r14:"):
            with self.store.conn:
                self.staff_v14.callback(update_id, callback)
            return
        if (isinstance(data, str) and data.startswith("hj:task:")
                and self.settings.task_suggestions_enabled):
            with self.store.conn:
                if self.dialogue.decide(update_id=update_id, callback=callback,
                                        manager=self.manager):
                    return
        owner = self.settings.owner_user_id
        if (source.get("id") != owner or chat.get("id") != owner
                or chat.get("type") != "private" or source.get("is_bot")):
            return
        data = callback.get("data")
        if not isinstance(data, str):
            return
        found = re.fullmatch(r"hj:(approve|reject|done|history):([1-9][0-9]{0,8})", data)
        with self.store.conn:
            if not self.store.record_update(update_id):
                return
            release_click = re.fullmatch(
                r"hj:release:(confirm|cancel):([1-9][0-9]{0,8})", data
            )
            compose_click = re.fullmatch(r"hj:compose:(letter|sample|rule|list)", data)
            if data.startswith("dev:install:"):
                answer=self.developer.approve_install(update_id,callback)
            elif compose_click is not None:
                mode = compose_click.group(1)
                if mode == "list":
                    answer = self.writing.owner_command("/style_list", "/style_list", update_id)
                else:
                    answer = self.composer.begin(owner, mode)
            elif release_click is not None:
                answer = self.releases.decide(
                    release_click.group(1), int(release_click.group(2))
                )
            elif found is None:
                answer = "Кнопка устарела или неизвестна. /menu"
            else:
                command, number = found.group(1), found.group(2)
                if command == "history":
                    answer = self.manager.owner_command(
                        "/history", ["/history", number], update_id
                    ) or "История недоступна."
                else:
                    answer = self._owner_action("/" + command,
                                                ["/" + command, number], update_id)
            if self.settings.sending_enabled:
                self.store.queue(f"owner-callback:{update_id}", owner, answer)

    def _may_auto_question(self, chat_id: int) -> bool:
        return (
            self.settings.sending_enabled
            and self.settings.auto_questions_enabled
            and chat_id in self.settings.auto_question_chat_ids
            and chat_id in self.settings.operations_chat_ids
        )

    def _staff_answer(
        self, update_id: int, sender_id: int, answer: str,
        question: sqlite3.Row, chat_id: int, message_id: int,
    ) -> None:
        second_question = ""
        extracted_facts: dict[str, object] = {}
        if self._may_auto_question(chat_id) and question["answered_at"] is None:
            follow_up = getattr(self.analyzer, "follow_up", None)
            if callable(follow_up):
                try:
                    second_question = _safe_question(follow_up(
                        str(question["item_summary"]), str(question["question_text"]), answer,
                    ))
                except Exception as exc:
                    log.warning("Follow-up analysis failed: %s", type(exc).__name__)
        if self.settings.management_enabled:
            extractor = getattr(self.analyzer, "extract_reply", None)
            if callable(extractor):
                try:
                    extracted_facts = extractor(str(question["item_summary"]), answer)
                except Exception as exc:
                    log.warning("Staff reply analysis failed: %s", type(exc).__name__)
        with self.store.conn:
            if not self.store.record_update(update_id):
                return
            if self.settings.multichat_enabled:
                source_message = {"chat": {"id": chat_id, "type": "supergroup"},
                                  "message_id": message_id, "from": {"id": sender_id},
                                  "text": answer}
                self.multichat.record(source_message, "operations", update_id)
            if not self.store.record_answer(int(question["question_id"]), update_id, sender_id, answer):
                return
            if self.settings.management_enabled:
                item_id = int(question["item_id"])
                if self.staff_v14.active() and self.staff_v14.eligible(self.store.get_item(item_id)):
                    self.manager._history(item_id, "staff_answer", sender_id, answer)
                else:
                    self.manager.note_answer(item_id, sender_id, answer, extracted_facts)
            if self.settings.sending_enabled:
                item=self.store.get_item(int(question["item_id"]))
                if self.staff_v14.active() and self.staff_v14.eligible(item):
                    target=self.staff_v14.author(item)
                    if target is not None and target!=sender_id:
                        self.staff_v14.queue(f"review:{item['id']}:{update_id}:{target}",target,
                            f"💬 Ответ сотрудника по задаче #{item['id']}: {answer[:700]}")
                else:
                    self.store.queue(
                        f"auto-answer-owner:{update_id}", self.settings.owner_user_id,
                        f"💬 Ответ сотрудника по задаче #{question['item_id']}: "
                        f"{answer[:700]}\nОткрой /digest для списка задач.",
                    )
            if second_question:
                self.store.queue_auto_question(
                    int(question["item_id"]), second_question, reply_to=message_id,
                )

    def _owner_command(self, update_id: int, text: str, message: dict | None = None) -> None:
        text = self.composer.consume(self.settings.owner_user_id, text.strip()) or text
        text = OWNER_BUTTONS.get(text.strip(), text)
        parts = text.strip().split(maxsplit=2)
        command = parts[0].split("@", 1)[0].lower()
        owner_id = self.settings.owner_user_id
        answer = "Неизвестная команда. /help"
        markup: dict | None = None
        new_answer = None
        if os.getenv("HJOPS_FOUNDATION_ENABLED")=="true":
            from .memory_journal import command as memory_command
            new_answer=memory_command(self.settings,self.store,text)
            if command=="/events":
                from .foundation_runtime import status
                new_answer=status(self.store.conn)
        if command=="/attendance_recover":
            from .attendance_recovery import recover
            new_answer=recover(self.staff_v14,text.strip().partition(" ")[2],owner_id)
        if command=="/api_budget":
            from .api_budget import report
            new_answer=report()
        if new_answer is None:
            new_answer = self.media_v1.apply_voice(text, update_id, self.staff_v14)
        if new_answer is None:
            new_answer = self.memory_v2.owner_command(text)
        if new_answer is None:
            new_answer = self.media_v1.owner_command(text)
        if new_answer is None:
            new_answer = self.shift_checklist.owner_command(text)
        stock_answer = self.stock_v22.owner_command(text, owner_id) if new_answer is None else None
        iiko_answer = self.iiko.command(text) if new_answer is None and stock_answer is None else None
        jackside_answer = self.jackside.command(text) if new_answer is None and stock_answer is None and iiko_answer is None else None
        if new_answer is not None:
            answer = new_answer
        elif stock_answer is not None:
            answer = stock_answer
        elif iiko_answer is not None:
            answer = iiko_answer
        elif jackside_answer is not None:
            answer = jackside_answer
        elif self.owner_control.accept(update_id, text, message):
            return
        elif self.staff_v14.manager_command(owner_id, update_id, text,allow_dialogue=False):
            return
        elif self.owner_intents.accepts(text,message):
            self.owner_intents.enqueue(update_id,text,message)
            return
        elif not text.startswith("/") and self.staff_v14.manager_command(owner_id,update_id,text):
            return
        elif command in {"/start", "/help", "/menu"}:
            answer = (
                "Hi, Jack Ops (пилот).\n"
                "/digest — сводка и задачи\n"
                "/iiko, /iiko_stock, /iiko_prices, /iiko_finance — данные iiko\n"
                "/iiko_stock_raw НАЗВАНИЕ — исходный остаток без фильтра\n"
                "/jackside, /jackside_purchases, /jackside_redeemed — VAULT\n"
                "/jackside_pending, /jackside_catalog, /jackside_player НИК — карты и каталог\n"
                "/stock_policy, /stock_catalog, /stock_mode — режимы складского контроля\n"
                "/tournament_day ДАТА ВРЕМЯ, /tournament_days, /perish_status — скоропорт\n"
                "/people, /person_set, /memory_find — память и люди\n"
                "/media_status, /media_on, /media_chat — медиа (явное включение)\n"
                "/checklist_template, /checklist_set, /checklist_status — чек-лист смены\n"
                "/board — утверждённые задачи с исполнителями и сроками\n"
                "/task_proposals — отдельно неподтверждённые предложения\n"
                "/assign ID имя, /due ID ISO — ответственный и срок\n"
                "/history ID — история поручения\n"
                "/remember КЛЮЧ текст, /knowledge — память клуба\n"
                "/sources — шесть Telegram-источников\n"
                "/health — состояние очередей и рабочих процессов\n"
                "/capabilities — единый каталог возможностей владельца\n"
                "/jc_excel ID — повторно получить актуальный Excel\n"
                "/jc_rating_month YYYY-MM — рейтинговый месяц (R4.9)\n"
                "/signals — вопросы и жалобы игроков\n"
                "/replydraft ID — приватный черновик ответа, без отправки игроку\n"
                "/postdraft ЗАДАЧА — приватный черновик поста канала\n"
                "/learn — предложения знаний из чатов; /learn_refresh — найти новые; /learn_approve ID, /learn_reject ID\n"
                "/style_add ТЕКСТ — сохранить твой пример письма\n"
                "/style_rule ПРАВИЛО, /style_list, /style_forget ID — стиль\n"
                "/letter ЗАДАЧА — создать черновик письма\n"
                "/letter_show ID, /letter_edit ID ТЕКСТ — показать, исправить и обучить\n"
                "/letter_forget ID — удалить черновик и связанную правку\n"
                "Сотрудникам: /report ID результат, /shift open|close отчёт\n"
                "/approve ID — подтвердить пункт\n"
                "/reject ID — отклонить\n"
                "/done ID — отметить выполнение\n"
                "/ask ID текст — отправить вопрос в исходный рабочий чат "
                "(только для одобренных пунктов и при включённой отправке).\n"
                "Автоуточнения — только в явно разрешённой тестовой группе, "
                "до 2 на задачу и 10 в сутки по Москве.\n"
                "Рейтинги, закупки и оплаты не изменяются."
            )
            if legacy_development_enabled():
                answer += "\n/dev ЗАДАЧА — разработка кода, /dev_models — модели, /dev_status — состояние."
            else:
                answer += "\nТехническая разработка — в ChatGPT. /dev_status, /dev_stop — старый контур."
            if self.settings.updates_enabled:
                answer += "\n/update — проверить новый релиз, /update_status — состояние обновления."
            else:
                answer += "\nОбновления VPS — через ChatGPT. /update_status — состояние старого канала."
            markup = owner_menu(updates_enabled=self.settings.updates_enabled)
            answer += "\nR1.4: /team_setup ID_АРТЁМА ID_ИЛЬИ, /r14_tasks, /onshift, /newtask, /train, /repeat."
            if self.staff_v14.active():
                markup["keyboard"].append([{"text": "/r14_tasks"}, {"text": "/onshift"}])
        elif command=="/health":
            from .foundation_health import render
            answer=render(self.store.conn)
        elif command in {"/digest", "/status"}:
            answer = self.store.digest()
        elif command == "/sources":
            answer = self.multichat.sources()
        elif command == "/signals":
            answer = self.multichat.feedback()
        elif command == "/replydraft":
            answer = self.multichat.reply_draft(int(parts[1])) if len(parts) > 1 and parts[1].isdigit() else "Формат: /replydraft ID"
        elif command == "/post_draft_menu":
            answer = self.composer.begin(owner_id, "post")
        elif command == "/postdraft":
            answer = self.multichat.post_draft(text.partition(" ")[2], self.analyzer)
        elif command in {"/learn", "/learn_refresh"}:
            from .knowledge_review import inbox
            answer = inbox(self.multichat, self.analyzer, str(update_id), refresh=command == "/learn_refresh")
        elif command in {"/learn_approve", "/learn_reject", "/learn_replace"}:
            answer = self.multichat.review(int(parts[1]), command != "/learn_reject", owner_id, replace=command=="/learn_replace") if len(parts) > 1 and parts[1].isdigit() else f"Формат: {command} ID"
        elif command in {"/board", "/tasks", "/task_proposals", "/assign", "/due", "/history", "/remember", "/knowledge"}:
            answer = self.manager.owner_command(command, parts, update_id) or "Неизвестная команда. /help"
            if command in {"/board", "/tasks"}:
                markup = board_markup(self.store)
        elif command == "/writing_menu":
            answer = (
                "✉️ Редактор писем\n"
                "Напиши /style_add ТВОЙ ТЕКСТ, чтобы запомнить свой стиль.\n"
                "/style_list — список образцов и правил.\n"
                "/letter КОМУ И О ЧЁМ — получить черновик.\n"
                "/letter_edit ID ПОЛНЫЙ ТЕКСТ — исправить и обучить."
            )
            markup = writing_markup()
        elif command == "/update":
            answer = self.releases.request(update_id)
        elif command == "/update_status":
            answer = self.releases.status()
        elif command in {
            "/style_add", "/style_rule", "/style_list", "/style_forget",
            "/letter", "/letter_show", "/letter_edit", "/letter_forget",
        }:
            answer = self.writing.owner_command(command, text, update_id)
        elif command in {"/approve", "/reject", "/done", "/ask"}:
            answer = self._owner_action(command, parts, update_id)
        if self.settings.sending_enabled:
            self.store.queue(f"owner-response:{update_id}", owner_id, answer, markup=markup)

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
