"""Private writing desk that learns only from the owner's deliberate examples.

No email account is connected here. This module never sends to recipients,
changes tasks, or uses employee/group messages as training data.
"""

from __future__ import annotations

import re
from typing import Protocol


class DraftWriter(Protocol):
    def draft_letter(self, brief: str, examples: list[str], rules: list[str]) -> str: ...


_SECRET = re.compile(
    r"(?:api[_-]?key|access[_-]?token|password|парол[ья]|client[_-]?secret|"
    r"код\s+подтверждения|sk-[A-Za-z0-9_-]{8,})",
    re.IGNORECASE,
)
_MAX_SAMPLES = 50
_MAX_RULES = 20


def _validated(text: str, *, minimum: int, maximum: int) -> str:
    value = text.strip()
    if not (minimum <= len(value) <= maximum):
        return ""
    if _SECRET.search(value) or any(ord(char) < 32 and char not in "\r\n\t" for char in value):
        return ""
    return value


class WritingDesk:
    """Versioned owner examples, separate from operational task knowledge."""

    def __init__(self, settings, store, writer: DraftWriter | object) -> None:
        self.settings = settings
        self.store = store
        self.writer = writer
        store.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS writing_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                source_update_id INTEGER UNIQUE,
                source_draft_id INTEGER UNIQUE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS writing_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                source_update_id INTEGER NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS writing_drafts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                brief TEXT NOT NULL,
                latest_text TEXT NOT NULL,
                source_update_id INTEGER NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS writing_revisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                draft_id INTEGER NOT NULL REFERENCES writing_drafts(id),
                text TEXT NOT NULL,
                origin TEXT NOT NULL CHECK(origin IN ('model','owner')),
                source_update_id INTEGER NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

    def _audit(self, event_type: str) -> None:
        self.store.conn.execute(
            "INSERT INTO audit(event_type,actor_user_id) VALUES(?,?)",
            (event_type, self.settings.owner_user_id),
        )

    def _examples(self) -> list[str]:
        rows = self.store.conn.execute(
            "SELECT text FROM writing_samples ORDER BY updated_at DESC,id DESC LIMIT 6"
        ).fetchall()
        return [str(row["text"])[:1500] for row in reversed(rows)]

    def _rules(self) -> list[str]:
        rows = self.store.conn.execute(
            "SELECT text FROM writing_rules ORDER BY id DESC LIMIT 10"
        ).fetchall()
        return [str(row["text"]) for row in reversed(rows)]

    def owner_command(self, command: str, text: str, update_id: int) -> str:
        if not self.settings.writing_enabled:
            return "Редактор писем пока выключен. Для теста включи HJOPS_WRITING_ENABLED=true."

        tokens = text.strip().split(maxsplit=1)
        arg = tokens[1].strip() if len(tokens) == 2 else ""
        db = self.store.conn
        if command == "/style_add":
            sample = _validated(arg, minimum=40, maximum=2500)
            if not sample:
                return "Пришли свой текст длиной 40–2500 символов, без паролей и токенов."
            if db.execute("SELECT COUNT(*) FROM writing_samples").fetchone()[0] >= _MAX_SAMPLES:
                return "Хранилище образцов заполнено. Удали ненужный через /style_forget ID."
            cursor = db.execute(
                "INSERT INTO writing_samples(text,source_update_id) VALUES(?,?)",
                (sample, update_id),
            )
            self._audit("writing_sample_added")
            return f"Образец #{cursor.lastrowid} сохранён. Теперь он влияет на будущие черновики."

        if command == "/style_rule":
            rule = _validated(arg, minimum=10, maximum=250)
            if not rule:
                return "Правило должно содержать 10–250 символов без секретов."
            if db.execute("SELECT COUNT(*) FROM writing_rules").fetchone()[0] >= _MAX_RULES:
                return "Лимит правил достигнут. Удали одно через /style_forget rID."
            cursor = db.execute(
                "INSERT INTO writing_rules(text,source_update_id) VALUES(?,?)",
                (rule, update_id),
            )
            self._audit("writing_rule_added")
            return f"Правило r{cursor.lastrowid} сохранено."

        if command == "/style_list":
            sample_count = db.execute("SELECT COUNT(*) FROM writing_samples").fetchone()[0]
            rule_count = db.execute("SELECT COUNT(*) FROM writing_rules").fetchone()[0]
            ids = [str(row[0]) for row in db.execute(
                "SELECT id FROM writing_samples ORDER BY id DESC LIMIT 10"
            )]
            rules = ["r" + str(row[0]) for row in db.execute(
                "SELECT id FROM writing_rules ORDER BY id DESC LIMIT 10"
            )]
            return (
                f"Стиль Hi, Jack Club. Образцов: {sample_count}; правил: {rule_count}.\n"
                f"Последние образцы: {', '.join(ids) or 'нет'}.\n"
                f"Правила: {', '.join(rules) or 'нет'}.\n"
                "Удалить: /style_forget ID или /style_forget rID."
            )

        if command == "/style_forget":
            if arg.startswith("r") and arg[1:].isdigit():
                cursor = db.execute("DELETE FROM writing_rules WHERE id=?", (int(arg[1:]),))
            elif arg.isdigit():
                cursor = db.execute("DELETE FROM writing_samples WHERE id=?", (int(arg),))
            else:
                return "Формат: /style_forget ID (образец) или /style_forget rID (правило)."
            if cursor.rowcount:
                self._audit("writing_style_forgotten")
                return "Удалено из сохранённого стиля и будущих запросов к ИИ."
            return "Запись не найдена."

        if command == "/letter":
            brief = _validated(arg, minimum=12, maximum=1000)
            if not brief:
                return "Опиши адресата и цель письма (12–1000 символов), без секретов."
            generator = getattr(self.writer, "draft_letter", None)
            if not callable(generator):
                return "Для подготовки писем нужно включить GPT-анализ в настройках бота."
            try:
                draft = str(generator(brief, self._examples(), self._rules())).strip()
            except Exception:
                return "Не удалось подготовить черновик. Ничего не отправлено. Повтори запрос позже."
            if not draft or len(draft) > 2500:
                return "ИИ вернул пустой или слишком длинный текст. Ничего не сохранено и не отправлено."
            cursor = db.execute(
                "INSERT INTO writing_drafts(brief,latest_text,source_update_id) VALUES(?,?,?)",
                (brief, draft, update_id),
            )
            db.execute(
                "INSERT INTO writing_revisions(draft_id,text,origin,source_update_id) "
                "VALUES(?,?,'model',?)",
                (cursor.lastrowid, draft, update_id),
            )
            self._audit("writing_draft_created")
            return (
                f"✉️ Черновик #{cursor.lastrowid} (никуда не отправлен):\n\n{draft}\n\n"
                f"Поправить и обучить стиль: /letter_edit {cursor.lastrowid} ПОЛНЫЙ_ИСПРАВЛЕННЫЙ_ТЕКСТ"
            )

        if command in {"/letter_edit", "/letter_show", "/letter_forget"}:
            id_and_text = arg.split(maxsplit=1)
            number = id_and_text[0] if id_and_text else ""
            correction = id_and_text[1] if len(id_and_text) == 2 else ""
            if not number.isdigit():
                return f"Формат: {command} ID" + (" полный текст" if command == "/letter_edit" else "")
            draft_id = int(number)
            existing = db.execute(
                "SELECT id,latest_text FROM writing_drafts WHERE id=?", (draft_id,)
            ).fetchone()
            if existing is None:
                return "Черновик не найден."
            if command == "/letter_show":
                return f"✉️ Черновик #{draft_id}:\n\n{existing['latest_text']}"
            if command == "/letter_forget":
                db.execute("DELETE FROM writing_samples WHERE source_draft_id=?", (draft_id,))
                db.execute("DELETE FROM writing_revisions WHERE draft_id=?", (draft_id,))
                db.execute("DELETE FROM writing_drafts WHERE id=?", (draft_id,))
                self._audit("writing_draft_forgotten")
                return "Черновик, все его версии и связанный учебный образец удалены."
            revised = _validated(correction, minimum=40, maximum=2500)
            if not revised:
                return "Пришли полный исправленный текст (40–2500 символов), без секретов."
            db.execute(
                "UPDATE writing_drafts SET latest_text=? WHERE id=?", (revised, draft_id),
            )
            db.execute(
                "INSERT INTO writing_revisions(draft_id,text,origin,source_update_id) "
                "VALUES(?,?,'owner',?)",
                (draft_id, revised, update_id),
            )
            already_learned = db.execute(
                "SELECT 1 FROM writing_samples WHERE source_draft_id=?", (draft_id,)
            ).fetchone()
            if not already_learned and db.execute(
                "SELECT COUNT(*) FROM writing_samples"
            ).fetchone()[0] >= _MAX_SAMPLES:
                self._audit("writing_draft_corrected_without_learning")
                return (
                    "Исправление сохранено, но стиль не обновлён: достигнут лимит "
                    "образцов. Удали ненужный через /style_forget ID."
                )
            db.execute(
                "INSERT INTO writing_samples(text,source_draft_id) VALUES(?,?) "
                "ON CONFLICT(source_draft_id) DO UPDATE SET "
                "text=excluded.text,updated_at=CURRENT_TIMESTAMP",
                (revised, draft_id),
            )
            self._audit("writing_draft_corrected_and_learned")
            return "Исправление сохранено как новая версия, а твой текст добавлен к стилю."

        return "Неизвестная команда редактора писем. /help"
