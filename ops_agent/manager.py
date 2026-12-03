"""Persistent operational management: tasks, staff reports, knowledge, and routines.

No supplier, iiko, ranking, payment, or tournament write access is exposed.
All outgoing messages are persisted through the existing allowlisted outbox.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .ai import Finding
    from .core import Settings, Store


MSK = ZoneInfo("Europe/Moscow")
_KEY = re.compile(r"^[a-zA-Zа-яА-ЯёЁ0-9_-]{2,45}$")


def as_utc(value: str, now: datetime | None = None) -> str | None:
    """Accept only explicit, timezone-aware future dates, at most 60 days out."""
    now = now or datetime.now(timezone.utc)
    try:
        candidate = datetime.fromisoformat(value.strip())
        if candidate.tzinfo is None:
            return None
        candidate = candidate.astimezone(timezone.utc)
        if not now - timedelta(minutes=5) < candidate < now + timedelta(days=60):
            return None
        return candidate.strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OverflowError):
        return None


def _show_date(value: str | None) -> str:
    if not value:
        return "не задан"
    utc = datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    return utc.astimezone(MSK).strftime("%d.%m %H:%M МСК")


def _grounded_name(name: str, message: str) -> str:
    """Reject names suggested by the model but absent from the source text."""
    name = " ".join(name.strip().split())[:60]
    if not name or re.search(r"[<>@/:\\]", name):
        return ""
    source = message.casefold().replace("ё", "е")
    name_first = name.split()[0].casefold().replace("ё", "е")
    # Handle simple Russian case endings without claiming general morphology.
    stem = name_first[:max(3, len(name_first) - 2)]
    return name if stem and stem in source else ""


class Manager:
    """Large, testable R1 operations block independent of any external system."""

    def __init__(self, settings: "Settings", store: "Store") -> None:
        self.settings = settings
        self.store = store
        self.store.conn.executescript("""
            CREATE TABLE IF NOT EXISTS task_details (
                item_id INTEGER PRIMARY KEY REFERENCES work_items(id),
                assignee TEXT NOT NULL DEFAULT '',
                due_at_utc TEXT,
                reported_at TEXT,
                report TEXT NOT NULL DEFAULT '',
                reported_by INTEGER,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS task_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id INTEGER NOT NULL REFERENCES work_items(id),
                action TEXT NOT NULL,
                actor_user_id INTEGER,
                detail TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS knowledge (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                approved_by INTEGER NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS shift_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shift_date TEXT NOT NULL,
                phase TEXT NOT NULL CHECK(phase IN ('open','close')),
                source_chat_id INTEGER NOT NULL,
                sender_user_id INTEGER NOT NULL,
                text TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS routine_events (
                event_key TEXT PRIMARY KEY,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
        """)

    def _history(self, item_id: int, action: str, actor: int | None, detail: str = "") -> None:
        self.store.conn.execute(
            "INSERT INTO task_history(item_id,action,actor_user_id,detail) VALUES(?,?,?,?)",
            (item_id, action, actor, detail[:1000]),
        )

    def capture(self, item_id: int, finding: "Finding", source_text: str) -> None:
        if not self.settings.management_enabled:
            return
        assignee = _grounded_name(finding.assignee, source_text)
        due = as_utc(finding.due_at_msk) if finding.due_at_msk else None
        self.store.conn.execute(
            "INSERT OR IGNORE INTO task_details(item_id,assignee,due_at_utc) VALUES(?,?,?)",
            (item_id, assignee, due),
        )
        self._history(item_id, "created", None, f"responsible={assignee};due={due}")
        if finding.priority == "high" and self.settings.sending_enabled:
            self.store.queue(
                f"manager-high:{item_id}", self.settings.owner_user_id,
                f"⚠️ Важная задача #{item_id}: {finding.summary[:280]}\n"
                f"Ответственный: {assignee or 'не установлен'}; срок: {_show_date(due)}",
            )

    def note_answer(self, item_id: int, sender_id: int, answer: str,
                    facts: dict[str, object] | None = None) -> None:
        self._history(item_id, "staff_answer", sender_id, answer)
        if not facts:
            return
        assignee = _grounded_name(str(facts.get("assignee", "")), answer)
        due = as_utc(str(facts.get("due_at_msk", "")))
        if assignee:
            self.store.conn.execute(
                "INSERT INTO task_details(item_id,assignee) VALUES(?,?) "
                "ON CONFLICT(item_id) DO UPDATE SET assignee=excluded.assignee,"
                "updated_at=CURRENT_TIMESTAMP", (item_id, assignee),
            )
            self._history(item_id, "assignee_from_staff", sender_id, assignee)
        if due:
            self.store.conn.execute(
                "INSERT INTO task_details(item_id,due_at_utc) VALUES(?,?) "
                "ON CONFLICT(item_id) DO UPDATE SET due_at_utc=excluded.due_at_utc,"
                "updated_at=CURRENT_TIMESTAMP", (item_id, due),
            )
            self._history(item_id, "deadline_from_staff", sender_id, due)
        if facts.get("reported_done") is True:
            self.store.conn.execute(
                "INSERT INTO task_details(item_id,reported_at,report,reported_by) "
                "VALUES(?,CURRENT_TIMESTAMP,?,?) "
                "ON CONFLICT(item_id) DO UPDATE SET reported_at=CURRENT_TIMESTAMP,"
                "report=excluded.report,reported_by=excluded.reported_by,updated_at=CURRENT_TIMESTAMP",
                (item_id, answer[:1000], sender_id),
            )
            self._history(item_id, "completion_claim", sender_id, answer)

    def board(self, *, proposals=False, digest_at: datetime | None = None) -> str:
        status = "pending" if proposals else "approved"
        daily_digest = digest_at is not None and not proposals
        cutoff = (
            digest_at.astimezone(timezone.utc).isoformat(sep=" ")[:-6]
            if digest_at is not None and daily_digest else None
        )
        params = {"status": status, "cutoff": cutoff}
        rows = self.store.conn.execute(
            "SELECT w.id,w.status,w.priority,w.summary,d.assignee,d.due_at_utc,d.reported_at "
            "FROM work_items w LEFT JOIN task_details d ON d.item_id=w.id "
            "WHERE w.status=:status "
            "ORDER BY COALESCE(d.due_at_utc < :cutoff, 0) DESC,(w.priority='high') DESC,"
            "(d.due_at_utc IS NULL),d.due_at_utc,w.id DESC LIMIT 10", params,
        ).fetchall()
        total, overdue = self.store.conn.execute(
            "SELECT COUNT(*),COUNT(CASE WHEN d.due_at_utc < :cutoff THEN 1 END) "
            "FROM work_items w LEFT JOIN task_details d ON d.item_id=w.id "
            "WHERE w.status=:status", params,
        ).fetchone()
        if daily_digest:
            heading = f"Hi, Jack Ops — открытые утверждённые задачи: {total}"
            if overdue:
                heading += f" · просрочено: {overdue}"
        else:
            heading = "Предложения на проверку (не поручения)" if proposals else "Hi, Jack Ops — задачи в работе"
        lines = [heading]
        for row in rows:
            reported = " · отчёт на проверке" if row["reported_at"] else ""
            lines.append(
                f"#{row['id']} {row['summary'][:170]}\n"
                f"  {row['assignee'] or 'Назначить ответственного'} · {_show_date(row['due_at_utc'])}{reported}"
            )
        if not rows: lines.append("Нет предложений." if proposals else "Открытых утверждённых задач нет.")
        if total>len(rows): lines.append(f"Показано {len(rows)} из {total}.")
        if not proposals and not daily_digest:
            pending=self.store.conn.execute("SELECT COUNT(*) FROM work_items WHERE status='pending'").fetchone()[0]
            if pending: lines.append(f"Предложения на проверку: {pending} — /task_proposals")
        return "\n".join(lines)[:3800]

    def knowledge_text(self, key: str | None = None) -> str:
        if key:
            row = self.store.conn.execute("SELECT key,value FROM knowledge WHERE key=?", (key,)).fetchone()
            return f"{row['key']}: {row['value']}" if row else "Правило не найдено."
        rows = self.store.conn.execute(
            "SELECT key,value FROM knowledge ORDER BY key LIMIT 25"
        ).fetchall()
        return "Утверждённые правила:\n" + (
            "\n".join(f"• {r['key']}: {r['value'][:140]}" for r in rows)
            if rows else "Пока нет. /remember КЛЮЧ описание"
        )

    def knowledge_context(self) -> str:
        rows = self.store.conn.execute("SELECT key,value FROM knowledge ORDER BY key LIMIT 30").fetchall()
        return "\n".join(f"{r['key']}: {r['value']}" for r in rows)[:2000]

    def owner_command(self, command: str, parts: list[str], update_id: int) -> str | None:
        if command in {"/board", "/tasks", "/task_proposals"}:
            return self.board(proposals=command=="/task_proposals")
        if command == "/knowledge":
            return self.knowledge_text(parts[1] if len(parts) > 1 else None)
        if command == "/remember":
            if len(parts) < 3 or not _KEY.fullmatch(parts[1]):
                return "Формат: /remember КЛЮЧ утверждённое правило"
            key, value = parts[1], parts[2].strip()
            if not (10 <= len(value) <= 1500):
                return "Правило должно содержать от 10 до 1500 символов."
            self.store.conn.execute(
                "INSERT INTO knowledge(key,value,approved_by) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
                "approved_by=excluded.approved_by,updated_at=CURRENT_TIMESTAMP",
                (key, value, self.settings.owner_user_id),
            )
            return f"Утверждённое правило «{key}» сохранено."
        if command not in {"/assign", "/due", "/history"}:
            return None
        if len(parts) < 2 or not parts[1].isdigit():
            return f"Формат: {command} ID значение"
        item_id = int(parts[1])
        if not self.store.get_item(item_id):
            return "Пункт не найден."
        if command == "/history":
            rows = self.store.conn.execute(
                "SELECT action,detail,created_at FROM task_history WHERE item_id=? "
                "ORDER BY id DESC LIMIT 15", (item_id,),
            ).fetchall()
            return "\n".join(
                f"{r['created_at']} {r['action']}: {r['detail']}" for r in rows
            )[:3600] or "История пока пуста."
        if len(parts) < 3:
            return f"Формат: {command} ID значение"
        detail = parts[2].strip()
        if command == "/assign":
            if not 2 <= len(detail) <= 60 or re.search(r"[<>@/:\\]", detail):
                return "Укажи краткое имя ответственного."
            self.store.conn.execute(
                "INSERT INTO task_details(item_id,assignee) VALUES(?,?) "
                "ON CONFLICT(item_id) DO UPDATE SET assignee=excluded.assignee,"
                "updated_at=CURRENT_TIMESTAMP", (item_id, detail),
            )
            self._history(item_id, "assigned", self.settings.owner_user_id, detail)
            return f"Задача #{item_id}: ответственный — {detail}."
        # /due 12 2026-12-03T18:00+03:00
        due = as_utc(detail)
        if due is None:
            return "Срок: /due ID 2026-12-03T18:00+03:00 (будущая дата в ISO формате)."
        self.store.conn.execute(
            "INSERT INTO task_details(item_id,due_at_utc) VALUES(?,?) "
            "ON CONFLICT(item_id) DO UPDATE SET due_at_utc=excluded.due_at_utc,"
            "updated_at=CURRENT_TIMESTAMP", (item_id, due),
        )
        self._history(item_id, "deadline_set", self.settings.owner_user_id, due)
        return f"Задача #{item_id}: срок — {_show_date(due)}."

    def staff_command(self, command: str, parts: list[str], update_id: int,
                      chat_id: int, sender_id: int) -> bool:
        if not self.settings.management_enabled or chat_id not in self.settings.operations_chat_ids:
            return False
        if command == "/report":
            if len(parts) < 3 or not parts[1].isdigit():
                return False
            item_id = int(parts[1])
            item = self.store.get_item(item_id)
            if item is None or item["source_chat_id"] != chat_id or item["status"] not in ("pending", "approved"):
                return False
            report = parts[2].strip()[:1000]
            if not report:
                return False
            self.store.conn.execute(
                "INSERT INTO task_details(item_id,reported_at,report,reported_by) "
                "VALUES(?,CURRENT_TIMESTAMP,?,?) "
                "ON CONFLICT(item_id) DO UPDATE SET reported_at=CURRENT_TIMESTAMP,"
                "report=excluded.report,reported_by=excluded.reported_by,updated_at=CURRENT_TIMESTAMP",
                (item_id, report, sender_id),
            )
            self._history(item_id, "staff_report", sender_id, report)
            if self.settings.sending_enabled:
                self.store.queue(
                    f"manager-report:{update_id}", self.settings.owner_user_id,
                    f"✅ Сотрудник сообщил по задаче #{item_id}: {report}\n"
                    "Это отчёт, не подтверждение закрытия. Проверь и используй /done ID.",
                )
            return True
        if command == "/shift" and len(parts) >= 3:
            phase = parts[1].lower()
            if phase not in {"open", "close"}:
                return False
            shift_date = datetime.now(MSK).strftime("%Y-%m-%d")
            report = parts[2].strip()[:1000]
            if not report:
                return False
            self.store.conn.execute(
                "INSERT INTO shift_reports(shift_date,phase,source_chat_id,sender_user_id,text) "
                "VALUES(?,?,?,?,?)", (shift_date, phase, chat_id, sender_id, report),
            )
            if self.settings.sending_enabled:
                self.store.queue(
                    f"manager-shift-report:{update_id}", self.settings.owner_user_id,
                    f"📋 Отчёт смены ({phase}; {shift_date}): {report}",
                )
            return True
        return False

    def tick(self, now: datetime | None = None) -> int:
        """Run idempotent time-based checks. Only explicit test-chat sending is permitted."""
        if not self.settings.management_enabled or not self.settings.sending_enabled:
            return 0
        now = now or datetime.now(timezone.utc)
        local = now.astimezone(MSK)
        today = local.strftime("%Y-%m-%d")
        from .staff_v14 import enabled as r14_enabled
        active_r14 = bool(self.store.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='r14_team'").fetchone()) and r14_enabled(self.settings,self.store.conn)
        planned: list[tuple[str, int, str, int | None]] = []
        if local.hour >= 11:
            planned.append((f"daily-digest:{today}", self.settings.owner_user_id,
                            self.board(digest_at=now), None))
        if 13 <= local.hour < 15 and (local.hour > 13 or local.minute >= 30):
            for chat_id in self.settings.routine_chat_ids:
                planned.append((
                    f"opening-check:{chat_id}:{today}", chat_id,
                    ("📋 Hi, Jack Ops — подготовка к открытию (14:00 МСК). "
                    "Кто пришёл — подтвердите присутствие. Если работает один сотрудник, "
                    "он отвечает и за зал/турнир, и за бар/кальяны. "
                    "Отчёт: /shift open что готово и что требует внимания."
                    if active_r14 else
                    "📋 Hi, Jack Ops — подготовка к открытию (14:00 МСК). "
                    "Артём: столы, карты, фишки, стеки и турнир. "
                    "Илья: чистая посуда, бар, холодильники, кальяны. "
                    "Отчёт: /shift open что готово и что требует внимания."), None,
                ))
        if local.hour > 14 or (local.hour == 14 and local.minute >= 20):
            for chat_id in self.settings.routine_chat_ids:
                opening = self.store.conn.execute(
                    "SELECT 1 FROM shift_reports WHERE shift_date=? AND phase='open' "
                    "AND source_chat_id=? LIMIT 1", (today, chat_id),
                ).fetchone()
                if opening is None:
                    planned.append((
                        f"opening-no-report:{chat_id}:{today}", self.settings.owner_user_id,
                        f"⚠️ По состоянию на {local:%H:%M} МСК нет подтверждённого "
                        "отчёта открытия смены. Уточни готовность клуба.", None,
                    ))
        due_rows = self.store.conn.execute(
            "SELECT w.id,w.summary,w.source_chat_id,d.assignee,d.due_at_utc "
            "FROM work_items w JOIN task_details d ON d.item_id=w.id "
            "WHERE w.status='approved' AND d.due_at_utc IS NOT NULL"
        ).fetchall()
        for row in due_rows:
            if active_r14 and self.store.conn.execute("SELECT 1 FROM r14_tasks WHERE item_id=?",(row["id"],)).fetchone():
                continue
            due = datetime.strptime(row["due_at_utc"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            diff = (due - now).total_seconds()
            task_id = row["id"]
            if 0 < diff <= 3600 and row["source_chat_id"] in self.settings.routine_chat_ids:
                planned.append((
                    f"due-soon:{task_id}:{row['due_at_utc']}", row["source_chat_id"],
                    f"⏳ Задача #{task_id}, до {_show_date(row['due_at_utc'])}: "
                    f"{row['summary'][:200]}. {row['assignee'] or 'Ответственный'}, "
                    "подтверди статус или отправь /report ID результат.", None,
                ))
            if diff < -1800:
                planned.append((
                    f"due-overdue:{task_id}:{row['due_at_utc']}", self.settings.owner_user_id,
                    f"🚨 Просрочена задача #{task_id} (срок {_show_date(row['due_at_utc'])}): "
                    f"{row['summary'][:240]}.", None,
                ))
        sent = 0
        with self.store.conn:
            for key, chat_id, text, reply_to in planned:
                if chat_id != self.settings.owner_user_id and chat_id not in self.settings.routine_chat_ids:
                    continue
                if self.store.conn.execute(
                    "SELECT 1 FROM routine_events WHERE event_key=?", (key,)
                ).fetchone():
                    continue
                # Count all routine group events reserved since Moscow midnight.
                if chat_id != self.settings.owner_user_id:
                    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
                    cutoff = day_start.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                    count = self.store.conn.execute(
                        "SELECT COUNT(*) FROM routine_events WHERE created_at>=? "
                        "AND (event_key LIKE 'opening-check:%' OR event_key LIKE 'due-soon:%')",
                        (cutoff,),
                    ).fetchone()[0]
                    if count >= 10:
                        continue
                self.store.conn.execute("INSERT INTO routine_events(event_key) VALUES(?)", (key,))
                self.store.queue(f"routine:{key}", chat_id, text, reply_to)
                sent += 1
        return sent
