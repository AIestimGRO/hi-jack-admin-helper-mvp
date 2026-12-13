"""Read-only multi-source observation, audience triage, owner-confirmed learning.

No method in this module can send a public message or alter club applications.
Only the existing owner-private outbox is used for daily summaries.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from .private_profiles import load_private_profile

if TYPE_CHECKING:
    from .core import Settings, Store


log = logging.getLogger(__name__)
_ROLES = (
    ("operations", "Операционный"),
    ("strategy", "Руководство"),
    ("staff", "Общий рабочий"),
    ("dealer", "Дилерский"),
    ("channel", "Канал клуба"),
    ("comments", "Комментарии"),
)
_KEY = re.compile(r"^[a-zA-Zа-яА-ЯёЁ0-9_-]{2,45}$")
_SECRETS = re.compile(
    r"(?i)\b(?:api[_-]?key|access[_-]?token|token|password|парол[ья])\s*[:=]\s*\S+|"
    r"\bsk-(?:proj-)?[A-Za-z0-9_-]{12,}"
)


def observation_text(text: str) -> str:
    """Never retain or send obvious API tokens/passwords in learning samples."""
    return _SECRETS.sub("[скрыт секрет]", text)[:2000]


def _fallback_signal(text: str) -> dict[str, str]:
    low = text.casefold()
    if any(v in low for v in ("не начисли", "не получил", "потерял", "жалоб", "ошибк", "обман", "проблем", "не работает", "не пришло", "не засчит", "не вижу", "не открывается", "сбой", "ужас", "плохо", "дорого", "не понрав", "исчез", "опоздал")):
        return {"kind": "complaint", "summary": text[:250], "priority": "high"}
    if any(v in low for v in ("предлагаю", "хотелось бы", "сделайте", "лучше бы")):
        return {"kind": "suggestion", "summary": text[:250], "priority": "normal"}
    if "?" in text or any(v in low for v in ("почему", "подскажите", "как попасть", "во сколько", "когда будет", "можно ли", "где найти", "сколько стоит")):
        return {"kind": "question", "summary": text[:250], "priority": "normal"}
    return {"kind": "other", "summary": "", "priority": "normal"}


class MultichatDesk:
    def __init__(self, settings: "Settings", store: "Store") -> None:
        self.settings = settings
        self.store = store
        # CREATE IF NOT EXISTS only: safe on an R1/R1.2 SQLite database.
        self.store.conn.executescript("""
            CREATE TABLE IF NOT EXISTS observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                sender_id INTEGER NOT NULL DEFAULT 0,
                body TEXT NOT NULL,
                thread_root_id INTEGER,
                origin_chat_id INTEGER,
                origin_message_id INTEGER,
                edit_count INTEGER NOT NULL DEFAULT 0,
                first_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                last_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(chat_id,message_id)
            );
            CREATE INDEX IF NOT EXISTS idx_observations_seen ON observations(first_seen);
            CREATE TABLE IF NOT EXISTS audience_signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                observation_id INTEGER NOT NULL UNIQUE REFERENCES observations(id),
                kind TEXT NOT NULL CHECK(kind IN ('question','complaint','suggestion')),
                summary TEXT NOT NULL,
                priority TEXT NOT NULL CHECK(priority IN ('normal','high')),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS knowledge_candidates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                digest TEXT NOT NULL UNIQUE,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending','approved','rejected')),
                reviewed_by INTEGER,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                reviewed_at TEXT
            );
            CREATE TABLE IF NOT EXISTS multichat_daily (
                day_msk TEXT PRIMARY KEY,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
        """)

    def record(self, message: dict, role: str, update_id: int,
               edited: bool = False) -> int | None:
        """Store a bounded, allowlisted message; edited updates overwrite content."""
        if not self.settings.multichat_enabled or role not in dict(_ROLES):
            return None
        chat = message.get("chat") or {}
        chat_id, message_id = chat.get("id"), message.get("message_id")
        if type(chat_id) is not int or type(message_id) is not int:
            return None
        if self.settings.source_role(chat_id, str(chat.get("type", ""))) != role:
            return None
        body = message.get("text") or message.get("caption") or ""
        if not isinstance(body, str) or not body.strip():
            return None
        body = observation_text(body)
        sender = message.get("from") or {}
        sender_id = sender.get("id") if isinstance(sender, dict) else None
        sender_id = sender_id if type(sender_id) is int else 0
        forward = message.get("forward_origin") or {}
        origin_chat_id = origin_message_id = None
        if isinstance(forward, dict) and forward.get("type") == "channel":
            channel = forward.get("chat") or {}
            if isinstance(channel, dict) and type(channel.get("id")) is int:
                origin_chat_id = channel["id"]
                origin_message_id = forward.get("message_id") if type(forward.get("message_id")) is int else None
        if origin_chat_id is None and isinstance(message.get("forward_from_chat"), dict):
            legacy = message["forward_from_chat"]
            if legacy.get("type") == "channel" and type(legacy.get("id")) is int:
                origin_chat_id = legacy["id"]
                origin_message_id = message.get("forward_from_message_id")
        if role == "comments" and origin_chat_id is None:
            root = message.get("message_thread_id")
            reply = message.get("reply_to_message") or {}
            if type(root) is not int and isinstance(reply, dict):
                root = reply.get("message_id")
            if type(root) is int:
                previous = self.store.conn.execute(
                    "SELECT origin_chat_id,origin_message_id FROM observations "
                    "WHERE chat_id=? AND message_id=?", (chat_id, root)
                ).fetchone()
                if previous is not None:
                    origin_chat_id, origin_message_id = previous[0], previous[1]
        thread = message.get("message_thread_id")
        if type(thread) is not int:
            reply = message.get("reply_to_message") or {}
            thread = reply.get("message_id") if isinstance(reply, dict) else None
        if type(thread) is not int:
            thread = None
        self.store.conn.execute(
            """INSERT INTO observations
               (chat_id,message_id,role,sender_id,body,thread_root_id,
                origin_chat_id,origin_message_id,edit_count)
               VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(chat_id,message_id) DO UPDATE SET
               body=excluded.body,thread_root_id=excluded.thread_root_id,
               origin_chat_id=COALESCE(excluded.origin_chat_id,observations.origin_chat_id),
               origin_message_id=COALESCE(excluded.origin_message_id,observations.origin_message_id),
               edit_count=observations.edit_count+?,last_seen=CURRENT_TIMESTAMP""",
            (chat_id, message_id, role, sender_id, body, thread,
             origin_chat_id, origin_message_id, int(edited), int(edited)),
        )
        return int(self.store.conn.execute(
            "SELECT id FROM observations WHERE chat_id=? AND message_id=?",
            (chat_id, message_id),
        ).fetchone()[0])

    def capture_feedback(self, observation_id: int | None, text: str, analyzer: object) -> None:
        if observation_id is None:
            return
        result = _fallback_signal(text)
        # Ordinary chat is already safely classified locally as "other".
        # Do not call the model merely to rediscover that it is not feedback.
        if result.get("kind") == "other":
            self.store.conn.execute("DELETE FROM audience_signals WHERE observation_id=?",
                                    (observation_id,))
            return
        classify = getattr(analyzer, "analyze_audience", None)
        if callable(classify):
            try:
                response = classify(text[:1600])
                if isinstance(response, dict):
                    result = response
            except Exception as exc:
                log.warning("Audience analysis failed: %s", type(exc).__name__)
        if result.get("kind") not in {"complaint", "question", "suggestion"}:
            self.store.conn.execute("DELETE FROM audience_signals WHERE observation_id=?",
                                    (observation_id,))
            return
        summary = str(result.get("summary", "")).strip()[:250]
        if not summary:
            self.store.conn.execute("DELETE FROM audience_signals WHERE observation_id=?",
                                    (observation_id,))
            return
        priority = result.get("priority") if result.get("priority") in {"normal", "high"} else "normal"
        self.store.conn.execute(
            "INSERT OR IGNORE INTO audience_signals(observation_id,kind,summary,priority) "
            "VALUES(?,?,?,?) ON CONFLICT(observation_id) DO UPDATE SET "
            "kind=excluded.kind,summary=excluded.summary,priority=excluded.priority",
            (observation_id, result["kind"], summary, priority),
        )

    def sources(self) -> str:
        if not self.settings.multichat_enabled:
            return "Мультичат пока отключён: HJOPS_MULTICHAT_ENABLED=false."
        configured = {
            "operations": self.settings.operations_chat_ids,
            "strategy": self.settings.strategy_chat_ids,
            "dealer": self.settings.dealer_chat_ids,
            "staff": self.settings.staff_chat_ids,
            "channel": self.settings.channel_chat_ids,
            "comments": self.settings.comments_chat_ids,
        }
        lines = ["Hi, Jack Ops — подключённые источники"]
        for role, name in _ROLES:
            ids = configured[role]
            lines.append(f"{name}: {', '.join(map(str, sorted(ids))) if ids else 'не подключён'}")
        lines.append("Чтение — по allowlist. Публичные ответы и публикации отключены.")
        return "\n".join(lines)

    def feedback(self) -> str:
        if not self.settings.multichat_enabled:
            return "Мультичат отключён."
        rows = self.store.conn.execute(
            """SELECT s.id,s.kind,s.summary,s.priority,o.chat_id,o.message_id,
                      o.origin_chat_id,o.origin_message_id
               FROM audience_signals s JOIN observations o ON s.observation_id=o.id
               ORDER BY (s.priority='high') DESC,s.id DESC LIMIT 15"""
        ).fetchall()
        labels = {"question": "вопрос", "complaint": "жалоба", "suggestion": "предложение"}
        lines = ["Hi, Jack Ops — обратная связь игроков"]
        for row in rows:
            line = f"#{row['id']} [{labels[row['kind']]}]: {row['summary']}"
            line += f"\n  ↳ источник: {row['chat_id']}/{row['message_id']}"
            if row["origin_chat_id"] is not None:
                line += f"; публикация: {row['origin_chat_id']}/{row['origin_message_id']}"
            lines.append(line)
        if not rows:
            lines.append("Пока нет вопросов, жалоб или предложений.")
        lines.append("/replydraft ID — приватный черновик; публичная отправка запрещена.")
        return "\n".join(lines)[:3800]

    def reply_draft(self, signal_id: int) -> str:
        if not self.settings.multichat_enabled:
            return "Мультичат отключён."
        row = self.store.conn.execute(
            "SELECT kind,summary FROM audience_signals WHERE id=?", (signal_id,)
        ).fetchone()
        if row is None:
            return "Обращение не найдено."
        if row["kind"] == "complaint":
            reply = "Спасибо, что сообщили. Проверим ситуацию и вернёмся с ответом после уточнения фактов."
        elif row["kind"] == "suggestion":
            reply = "Спасибо за идею! Передадим её руководству для обсуждения."
        else:
            reply = "Спасибо за вопрос! Проверим актуальные условия и уточним информацию."
        return f"Черновик ответа по обращению #{signal_id} (НЕ отправлен):\n{reply}\n\nТема: {row['summary'][:180]}"

    def post_draft(self, brief: str, analyzer: object) -> str:
        """Private editorial draft from offline profile or recent channel; never publishes."""
        if not self.settings.multichat_enabled:
            return "Мультичат отключён."
        brief = observation_text(brief.strip())
        if not 10 <= len(brief) <= 1500:
            return "Опиши пост (от 10 до 1500 символов), подтверждённые дату и условия."
        writer = getattr(analyzer, "draft_channel_post", None)
        if not callable(writer):
            return "Для подготовки анонса нужна GPT-аналитика; ничего не опубликовано."
        profile = load_private_profile(
            self.settings.channel_profile_path, frozenset({"style", "examples"})
        )
        examples = list(profile.get("examples", []))
        if not examples:
            examples = list(reversed([row[0] for row in self.store.conn.execute(
                "SELECT body FROM observations WHERE role='channel' "
                "ORDER BY id DESC LIMIT 6"
            ).fetchall()]))
        style = str(profile.get("style", ""))
        if not examples and not style:
            return ("Профиль стиля канала пока не подключён и примеров публикаций нет. "
                    "Добавь утверждённый профиль, затем запроси черновик снова.")
        approved = "\n".join(row[0] for row in self.store.conn.execute(
            "SELECT key || ': ' || value FROM knowledge ORDER BY key LIMIT 25"
        ).fetchall())
        rules = ("Редакционный стиль (не источник фактов):\n" + style +
                 "\nУтверждённые правила клуба:\n" + approved)[:1800]
        try:
            draft = writer(brief, examples, rules)
        except Exception as exc:
            log.warning("Channel draft failed: %s", type(exc).__name__)
            return "Не удалось подготовить анонс; публикаций не было."
        if not isinstance(draft, str) or not draft.strip():
            return "Модель вернула пустой анонс; публикаций не было."
        return f"📰 Черновик поста (НЕ опубликован):\n\n{draft.strip()[:3200]}"

    def learn(self, analyzer: object) -> str:
        if not self.settings.multichat_enabled:
            return "Мультичат отключён."
        suggest = getattr(analyzer, "suggest_rules", None)
        if not callable(suggest):
            return "Для предложений правил нужна GPT-аналитика; наблюдения продолжают сохраняться."
        rows = self.store.conn.execute(
            "SELECT id,role,chat_id,message_id,body FROM observations "
            "WHERE role!='comments' AND first_seen>=datetime('now','-30 days') "
            "ORDER BY id DESC LIMIT 40"
        ).fetchall()
        if not rows:
            return "Пока нет новых сообщений для анализа."
        observations = [dict(row) for row in reversed(rows)]
        evidence = {row["id"]: row for row in observations}
        try:
            proposals = suggest(observations)
        except Exception as exc:
            log.warning("Knowledge proposal failed: %s", type(exc).__name__)
            return "Не удалось подготовить предложения. Попробуй позже."
        if not isinstance(proposals, list):
            return "Модель вернула некорректный ответ; ничего не сохранено."
        created = []
        for proposal in proposals[:3]:
            if not isinstance(proposal, dict):
                continue
            key, value = proposal.get("key"), proposal.get("value")
            ids = proposal.get("evidence_ids")
            if (not isinstance(key, str) or not _KEY.fullmatch(key)
                    or not isinstance(value, str) or not 10 <= len(value.strip()) <= 1500
                    or observation_text(value) != value
                    or not isinstance(ids, list) or not 1 <= len(ids) <= 5
                    or any(type(i) is not int or i not in evidence for i in ids)):
                continue
            sources = [{"role": evidence[i]["role"], "chat_id": evidence[i]["chat_id"],
                        "message_id": evidence[i]["message_id"],
                        "body_hash":hashlib.sha256(evidence[i]["body"].encode()).hexdigest()} for i in dict.fromkeys(ids)]
            identity=key+"\x00"+value
            if os.getenv("HJOPS_FOUNDATION_ENABLED")=="true": identity+="\x00"+json.dumps(sources,sort_keys=True)
            digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
            self.store.conn.execute(
                "INSERT OR IGNORE INTO knowledge_candidates(digest,key,value,evidence_json) "
                "VALUES(?,?,?,?)", (digest, key, value, json.dumps(sources, ensure_ascii=False)),
            )
            row = self.store.conn.execute(
                "SELECT id,status FROM knowledge_candidates WHERE digest=?", (digest,)
            ).fetchone()
            if row["status"] == "pending":
                created.append(f"#{row['id']} {key}: {value[:230]} \n  ↳ источники: " +
                               ", ".join(f"{s['role']} {s['chat_id']}/{s['message_id']}" for s in sources))
        if not created:
            return "Новых подтверждаемых правил не найдено. Ничего не утверждено."
        return ("Предложения для памяти клуба (пока НЕ действуют):\n" +
                "\n".join(created) + "\n/learn_approve ID — принять; /learn_reject ID — отклонить")[:3800]

    def review(self, candidate_id: int, approve: bool, owner: int, *, replace=False,
               corrected_value: str | None = None) -> str:
        if not self.settings.multichat_enabled or owner != self.settings.owner_user_id:
            return "Недостаточно прав."
        row = self.store.conn.execute(
            "SELECT key,value,status,evidence_json FROM knowledge_candidates WHERE id=?", (candidate_id,)
        ).fetchone()
        if row is None:
            return "Предложение не найдено."
        if row["status"] != "pending":
            return "Предложение уже рассмотрено."
        if approve and os.getenv("HJOPS_FOUNDATION_ENABLED")=="true":
            try:
                for source in json.loads(row["evidence_json"]):
                    current=self.store.conn.execute("SELECT body FROM observations WHERE chat_id=? AND message_id=?",(source["chat_id"],source["message_id"])).fetchone()
                    if not current or hashlib.sha256(current[0].encode()).hexdigest()!=source.get("body_hash"):
                        return "Источник предложения изменился, устарел или не имеет контрольного хэша. Запусти /learn_refresh для нового анализа."
            except (ValueError,TypeError,KeyError):return "Не удалось проверить источник правила. Запусти /learn_refresh для нового анализа."
        value = row["value"] if corrected_value is None else corrected_value
        if corrected_value is not None and (
                not approve or not 10 <= len(value) <= 1500 or observation_text(value) != value):
            return "Некорректная новая формулировка. Ничего не изменено."
        if approve:
            existing=self.store.conn.execute("SELECT value FROM knowledge WHERE key=?",(row["key"],)).fetchone()
            if existing and existing[0]!=value and not replace:
                if corrected_value is not None:
                    return "Есть отличающееся действующее правило. Сначала проверь его через /knowledge; новая формулировка не сохранена."
                return f"Правило уже существует и отличается. /learn_replace {candidate_id} — осознанно заменить; /learn_reject {candidate_id} — отклонить."
            if os.getenv("HJOPS_FOUNDATION_ENABLED")=="true":
                from .memory_journal import install
                install(self.store.conn)
        status = "approved" if approve else "rejected"
        changed = self.store.conn.execute(
            "UPDATE knowledge_candidates SET status=?,reviewed_by=?,reviewed_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND status='pending'", (status, owner, candidate_id),
        )
        if not changed.rowcount:
            return "Предложение уже рассмотрено."
        if approve:
            if corrected_value is not None:
                self.store.conn.execute(
                    "CREATE TABLE IF NOT EXISTS knowledge_candidate_corrections "
                    "(candidate_id INTEGER PRIMARY KEY, value TEXT NOT NULL, actor INTEGER NOT NULL, "
                    "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
                )
                self.store.conn.execute(
                    "INSERT INTO knowledge_candidate_corrections(candidate_id,value,actor) VALUES(?,?,?)",
                    (candidate_id, value, owner),
                )
            self.store.conn.execute(
                "INSERT INTO knowledge(key,value,approved_by) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
                "approved_by=excluded.approved_by,updated_at=CURRENT_TIMESTAMP",
                (row["key"], value, owner),
            )
            if os.getenv("HJOPS_FOUNDATION_ENABLED")=="true":
                from .memory_journal import evidence
                evidence(self.store.conn,row["key"],value,candidate_id)
                if corrected_value is not None:
                    self.store.conn.execute(
                        "UPDATE foundation_memory_versions SET source='owner_correction' "
                        "WHERE id=(SELECT MAX(id) FROM foundation_memory_versions WHERE key=? AND value=?)",
                        (row["key"], value),
                    )
            return f"Утверждено правило «{row['key']}»."
        return f"Предложение #{candidate_id} отклонено."

    def daily_tick(self, now: datetime | None = None, analyzer: object | None = None) -> int:
        if not self.settings.multichat_enabled or not self.settings.sending_enabled:
            return 0
        now = now or datetime.now(timezone.utc)
        moscow = now.astimezone(ZoneInfo("Europe/Moscow"))
        if moscow.hour < 14:
            return 0
        day = moscow.date().isoformat()
        with self.store.conn:
            self.store.conn.execute(
                "DELETE FROM observations WHERE first_seen<datetime('now','-30 days')"
            )
            inserted = self.store.conn.execute(
                "INSERT OR IGNORE INTO multichat_daily(day_msk) VALUES(?)", (day,)
            )
            if not inserted.rowcount:
                return 0
            counts = {row["role"]: row["n"] for row in self.store.conn.execute(
                "SELECT role,COUNT(*) n FROM observations "
                "WHERE first_seen>=datetime('now','-1 day') GROUP BY role"
            )}
            signals = self.store.conn.execute(
                "SELECT COUNT(*) FROM audience_signals WHERE created_at>=datetime('now','-1 day')"
            ).fetchone()[0]
            lines = ["📊 Hi, Jack Ops — наблюдения за сутки"]
            lines.extend(f"{name}: {counts.get(role, 0)}" for role, name in _ROLES)
            lines.append(f"Обращений игроков: {signals}. /signals — список; /learn — предложить правила.")
            if analyzer is not None and callable(getattr(analyzer, "suggest_rules", None)):
                lines.append("\n" + self.learn(analyzer)[:1500])
            self.store.queue(f"multichat-daily:{day}", self.settings.owner_user_id,
                             "\n".join(lines))
            from .knowledge_review import queue_cards
            queue_cards(self, f"daily-{day}", unseen=True)
        return 1
