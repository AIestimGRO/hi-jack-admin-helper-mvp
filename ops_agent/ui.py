"""Private Telegram keyboard layouts; button actions are validated by the agent."""

from __future__ import annotations


OWNER_BUTTONS = {
    "📊 Сводка": "/digest",
    "📋 Задачи": "/board",
    "✉️ Письма": "/writing_menu",
    "📚 Память": "/knowledge",
    "🌐 Источники": "/sources",
    "💬 Игроки": "/signals",
    "🧠 Обучение": "/learn",
    "📰 Анонсы": "/post_draft_menu",
    "🔄 Обновления": "/update",  # Recognize old reply keyboards safely.
    "🩺 Состояние": "/health",
    "❓ Помощь": "/help",
}


def owner_menu(*, updates_enabled: bool = True) -> dict:
    return {
        "keyboard": [
            [{"text": "📊 Сводка"}, {"text": "📋 Задачи"}],
            [{"text": "✉️ Письма"}, {"text": "📚 Память"}],
            [{"text": "🌐 Источники"}, {"text": "💬 Игроки"}],
            [{"text": "🧠 Обучение"}],
            [{"text": "📰 Анонсы"}],
            [{"text": "🔄 Обновления" if updates_enabled else "🩺 Состояние"}, {"text": "❓ Помощь"}],
        ],
        "resize_keyboard": True,
        "is_persistent": True,
    }


def board_markup(store) -> dict | None:
    rows = store.conn.execute(
        "SELECT id,status FROM work_items WHERE status IN ('pending','approved') "
        "ORDER BY (priority='high') DESC,id DESC LIMIT 8"
    ).fetchall()
    if not rows:
        return None
    buttons = []
    for row in rows:
        number = int(row["id"])
        if row["status"] == "pending":
            buttons.append([
                {"text": f"✅ Одобрить #{number}", "callback_data": f"hj:approve:{number}"},
                {"text": f"❌ Отклонить #{number}", "callback_data": f"hj:reject:{number}"},
            ])
        else:
            buttons.append([
                {"text": f"🏁 Выполнено #{number}", "callback_data": f"hj:done:{number}"},
                {"text": f"🔎 История #{number}", "callback_data": f"hj:history:{number}"},
            ])
    return {"inline_keyboard": buttons}


def writing_markup() -> dict:
    return {"inline_keyboard": [
        [{"text": "✍️ Написать письмо", "callback_data": "hj:compose:letter"}],
        [{"text": "🧠 Добавить свой пример", "callback_data": "hj:compose:sample"}],
        [{"text": "📌 Добавить правило", "callback_data": "hj:compose:rule"},
         {"text": "📚 Мой стиль", "callback_data": "hj:compose:list"}],
    ]}


class OwnerComposer:
    """One short-lived owner input prompt; never consumes staff/group messages."""

    INPUTS = {"letter": "/letter", "sample": "/style_add", "rule": "/style_rule",
              "post": "/postdraft"}

    def __init__(self, store) -> None:
        self.store = store
        store.conn.execute(
            "CREATE TABLE IF NOT EXISTS owner_composer ("
            "owner_id INTEGER PRIMARY KEY, mode TEXT NOT NULL, "
            "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )

    def begin(self, owner_id: int, mode: str) -> str:
        if mode not in self.INPUTS:
            raise ValueError("Invalid compose mode")
        self.store.conn.execute(
            "INSERT INTO owner_composer(owner_id,mode) VALUES(?,?) "
            "ON CONFLICT(owner_id) DO UPDATE SET mode=excluded.mode,created_at=CURRENT_TIMESTAMP",
            (owner_id, mode),
        )
        return {
            "letter": "✍️ Кому и о чём написать? Пришли задачу обычным сообщением, без команды.",
            "sample": "🧠 Пришли свой готовый текст (не меньше 40 символов). Я сохраню его как образец.",
            "rule": "📌 Напиши предпочтение к стилю (10–250 символов).",
            "post": "📰 Какой анонс подготовить? Пришли задачу обычным текстом. "
                    "Укажи подтверждённые условия, даты и время, если они нужны.",
        }[mode]

    def consume(self, owner_id: int, text: str) -> str | None:
        if text.startswith("/") or text in OWNER_BUTTONS:
            return None
        row = self.store.conn.execute(
            "SELECT mode FROM owner_composer WHERE owner_id=? AND "
            "created_at>=datetime('now','-30 minutes')", (owner_id,),
        ).fetchone()
        if not row:
            return None
        self.store.conn.execute("DELETE FROM owner_composer WHERE owner_id=?", (owner_id,))
        return self.INPUTS[row["mode"]] + " " + text
