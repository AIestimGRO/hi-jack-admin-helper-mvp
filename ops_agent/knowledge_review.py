"""Owner-private, source-bound review of suggested knowledge.

No model is used to infer approval or to rewrite a rule. The original
candidate is immutable; corrections require an exact-text preview.
"""
from __future__ import annotations

import hashlib
import json
import re

from .multichat import observation_text

_CARD = re.compile(r"knowledge-card:[^:]+:([1-9]\d{0,8})")
_EDIT = re.compile(r"knowledge-edit:([1-9]\d{0,8}):\d+")
_PREFIX = "Новая формулировка:\n"
_ORDINALS = {
    "первое": 1, "второе": 2, "третье": 3, "четвертое": 4,
    "пятое": 5, "шестое": 6, "седьмое": 7, "восьмое": 8,
    "девятое": 9, "десятое": 10,
}
_NUMBER = r"(?:№\s*|#\s*)?([1-9]\d{0,8})"
_ACTION = r"(утверждаю|утверди|принимаю|прими|одобряю|одобри|отклоняю|отклони|не утверждаю|источник|уточни|исправь)"
_LIST = {"покажи наблюдения", "покажи предложения", "покажи предложения знаний",
         "покажи новые наблюдения", "список наблюдений", "предложения для памяти"}


def authenticated(settings, message):
    chat = message.get("chat") or {}
    actor = message.get("from") or {}
    return (settings.multichat_enabled and settings.sending_enabled
            and settings.owner_user_id > 0 and chat.get("type") == "private"
            and chat.get("id") == settings.owner_user_id
            and type(actor.get("id")) is int and actor.get("id") == settings.owner_user_id
            and not actor.get("is_bot") and not message.get("sender_chat")
            and not any(message.get(k) for k in ("forward_origin", "forward_date", "forward_from",
                                                "forward_from_chat", "is_automatic_forward", "via_bot")))


def _candidate(desk, number):
    return desk.store.conn.execute(
        "SELECT id,key,value,status,evidence_json FROM knowledge_candidates WHERE id=?",
        (number,),
    ).fetchone()


def _button(label, data):
    return {"text": label, "callback_data": data}


def _markup(number):
    prefix = f"kl8:{number}:"
    return {"inline_keyboard": [
        [_button("✅ Утвердить", prefix + "approve"), _button("❌ Отклонить", prefix + "reject")],
        [_button("✏️ Уточнить", prefix + "edit"), _button("🔎 Источник", prefix + "source")],
    ]}


def queue_cards(desk, batch, *, unseen=False):
    """Bounded inbox; daily deliveries are not repeated for old candidates."""
    if not desk.settings.multichat_enabled or not desk.settings.sending_enabled:
        return 0
    rows = desk.store.conn.execute(
        "SELECT id,key,value FROM knowledge_candidates WHERE status='pending' ORDER BY id LIMIT 10"
    ).fetchall()
    for row in rows:
        number = row["id"]
        if unseen and desk.store.conn.execute(
            "SELECT 1 FROM outgoing WHERE event_key LIKE ?", (f"knowledge-card:%:{number}",)
        ).fetchone():
            continue
        desk.store.queue(
            f"knowledge-card:{batch}:{number}", desk.settings.owner_user_id,
            f"JACK • Наблюдение №{number}\n{row['value']}\n\n"
            f"Ключ: {row['key']}. Пока не действует.\n"
            "Ответь на эту карточку: «утверждаю», «отклони», «уточни» или «источник».",
            markup=_markup(number),
        )
    return len(rows)


def inbox(desk, analyzer, batch, *, refresh=False):
    if not desk.settings.multichat_enabled:
        return "Мультичат отключён."
    count = desk.store.conn.execute(
        "SELECT COUNT(*) FROM knowledge_candidates WHERE status='pending'"
    ).fetchone()[0]
    if refresh or not count:
        result = desk.learn(analyzer)
        count = desk.store.conn.execute(
            "SELECT COUNT(*) FROM knowledge_candidates WHERE status='pending'"
        ).fetchone()[0]
        if not count:
            return result
    queue_cards(desk, batch)
    return (f"Наблюдений на согласовании: {count}. Карточки (до 10) отправлены. "
            "Ничего не утверждено. /learn_refresh — найти новые предложения.")


def _source(desk, row):
    lines = [f"Источники наблюдения №{row['id']}:"]
    try:
        sources = json.loads(row["evidence_json"])
        if not isinstance(sources, list):
            raise ValueError("invalid sources")
        for source in sources[:5]:
            current = desk.store.conn.execute(
                "SELECT body FROM observations WHERE chat_id=? AND message_id=?",
                (source["chat_id"], source["message_id"]),
            ).fetchone()
            location = f"{source['role']} · чат {source['chat_id']} · сообщение {source['message_id']}"
            if not current:
                lines.append(location + ": исходный текст недоступен.")
            elif hashlib.sha256(current[0].encode()).hexdigest() != source.get("body_hash"):
                lines.append(location + ": источник изменён или не имеет контрольного хэша.")
            else:
                lines.append(location + "\n" + observation_text(current[0])[:500])
    except (ValueError, KeyError, TypeError):
        return "Не удалось проверить источники. Правило не изменено."
    return "\n\n".join(lines)[:3600]


def _send(desk, update, text, markup=None):
    desk.store.queue(f"knowledge-response:{update}", desk.settings.owner_user_id, text, markup=markup)


def _edit_prompt(desk, update, row):
    desk.store.queue(
        f"knowledge-edit:{row['id']}:{update}", desk.settings.owner_user_id,
        f"Уточнение наблюдения №{row['id']}\nТекущая формулировка: {row['value']}\n\n"
        "Ответь на это сообщение полной новой формулировкой правила (не только отличием). "
        "Покажу её перед сохранением. Ничего пока не изменено.",
    )


def _preview(desk, update, row, value):
    value = value.strip()
    if not 10 <= len(value) <= 1500 or observation_text(value) != value or value.startswith("/"):
        _send(desk, update, "Нужна полная формулировка от 10 до 1500 символов без секретов. Ничего не изменено.")
        return
    number = row["id"]
    desk.store.queue(
        f"knowledge-preview:{number}:{update}", desk.settings.owner_user_id,
        f"Наблюдение №{number} — новая версия, пока НЕ действует.\n"
        "Утверждение сохранит именно этот текст.\n\n" + _PREFIX + value,
        markup={"inline_keyboard": [[_button("✅ Сохранить новую версию", f"kl8:{number}:apply:{update}"),
                                     _button("Отмена", f"kl8:{number}:cancel:{update}")]]},
    )


def _outgoing(desk, message_id):
    if type(message_id) is not int:
        return None
    return desk.store.conn.execute(
        "SELECT event_key,text FROM outgoing WHERE target_chat_id=? AND sent_message_id=?",
        (desk.settings.owner_user_id, message_id),
    ).fetchone()


def _perform(desk, update, number, action, *, preview=None):
    row = _candidate(desk, number)
    if row is None:
        _send(desk, update, "Наблюдение не найдено.")
        return
    if action == "source":
        _send(desk, update, _source(desk, row))
        return
    if row["status"] != "pending":
        _send(desk, update, f"Наблюдение №{number} уже рассмотрено. Ничего не изменено.")
        return
    if action == "edit":
        _edit_prompt(desk, update, row)
    elif action == "cancel":
        _send(desk, update, "Правка не сохранена. Исходное наблюдение остаётся на согласовании.")
    elif action == "apply":
        value = preview["text"].partition(_PREFIX)[2] if preview else ""
        if not value:
            _send(desk, update, "Не найдена точная версия для утверждения.")
            return
        _send(desk, update, desk.review(number, True, desk.settings.owner_user_id, corrected_value=value))
    else:
        _send(desk, update, desk.review(number, action == "approve", desk.settings.owner_user_id))


def callback(desk, update, query):
    message = query.get("message") or {}
    if not authenticated(desk.settings, {"chat": message.get("chat"), "from": query.get("from")}):
        return
    found = re.fullmatch(r"kl8:([1-9]\d{0,8}):(approve|reject|edit|source|apply|cancel)(?::(\d+))?",
                         query.get("data") or "")
    if not found:
        return
    number, action, version = found.groups()
    origin = _outgoing(desk, message.get("message_id"))
    if not origin:
        return
    if action in {"apply", "cancel"}:
        if not version or origin["event_key"] != f"knowledge-preview:{number}:{version}":
            return
    else:
        card = _CARD.fullmatch(origin["event_key"])
        if version or not card or card[1] != number:
            return
    with desk.store.conn:
        if not desk.store.record_update(update):
            return
        if action in {"apply", "cancel"}:
            # Superseded previews and cancellations can never become approvals.
            latest = desk.store.conn.execute(
                "SELECT event_key FROM outgoing WHERE event_key LIKE ? ORDER BY id DESC LIMIT 1",
                (f"knowledge-preview:{number}:%",),
            ).fetchone()
            if not latest or latest[0] != origin["event_key"]:
                _send(desk, update, "Есть более новая формулировка. Ничего не изменено.")
                return
            # One decision per preview; cancellation invalidates old buttons.
            desk.store.conn.execute(
                "CREATE TABLE IF NOT EXISTS knowledge_preview_decisions "
                "(version INTEGER PRIMARY KEY, actor INTEGER NOT NULL, action TEXT NOT NULL)"
            )
            consumed = desk.store.conn.execute(
                "INSERT OR IGNORE INTO knowledge_preview_decisions VALUES(?,?,?)",
                (int(version), desk.settings.owner_user_id, action),
            )
            if not consumed.rowcount:
                _send(desk, update, "Эта версия уже рассмотрена.")
                return
        _perform(desk, update, int(number), action, preview=origin)


def _normalize(text):
    return re.sub(r"^джек[, !:]+\s*", "", text.strip(), flags=re.I)


def _parse(text, bound):
    clean = _normalize(text).casefold().replace("ё", "е").rstrip(".!")
    if clean in _LIST:
        return ("list", 0)
    if clean in {"найди новые наблюдения", "найди новые предложения знаний", "обнови наблюдения"}:
        return ("refresh", 0)
    if bound and clean.rstrip("?") in {
            "покажи источник", "почему ты так решил", "откуда это", "на основании чего",
            "покажи, на основании какой переписки ты сделал такой вывод"}:
        return ("source", bound)
    # A proposal may be referenced by number or by a reply to the bot's own
    # delivered card. Never infer an approval from an arbitrary sentence.
    for ordinal, number in _ORDINALS.items():
        clean = re.sub(rf"\b{ordinal}\s+(наблюдение|предложение)\b", rf"\1 {number}", clean)
        if bound:
            clean = re.sub(rf"^{ordinal}\s+", f"наблюдение {number} ", clean)
    patterns = (
        rf"{_ACTION}\s+(?:наблюдение|предложение)\s*{_NUMBER}",
        rf"(?:наблюдение|предложение)\s*{_NUMBER}\s+{_ACTION}",
        *((rf"{_ACTION}\s+{_NUMBER}",) if bound else ()),
    )
    action = None
    number = None
    for i, pattern in enumerate(patterns):
        match = re.fullmatch(pattern, clean)
        if match:
            action, number = (match[2], match[1]) if i == 1 else (match[1], match[2])
            break
    if not action and bound and re.fullmatch(_ACTION, clean):
        action, number = clean, str(bound)
    if not action:
        # A plain explicit rejection with a reason is not a conditional approval.
        reason = re.fullmatch(r"(.*(?:отклони|отклоняю)(?:\s+(?:наблюдение|предложение)\s*"+_NUMBER+r")?)[,:]\s*(?:это\s+)?разовая ситуация", clean)
        if reason:
            return _parse(reason[1], bound)
    if action:
        if bound and int(number) != bound:
            return ("ambiguous", 0)
        if action in {"отклоняю", "отклони", "не утверждаю"}:
            return ("reject", int(number))
        if action == "источник":
            return ("source", int(number))
        if action in {"уточни", "исправь"}:
            return ("edit", int(number))
        return ("approve", int(number))
    # Conditional approval must not become an approval of the old text.
    if re.search(r"\b(?:но|однако|если|при условии)\b", clean):
        explicit = re.search(r"\b(?:наблюдение|предложение)\s*"+_NUMBER, clean)
        if bound and (not explicit or int(explicit[1]) == bound):
            return ("edit", bound)
        if not bound and explicit:
            return ("edit", int(explicit[1]))
    if bound or re.search(r"\b(?:наблюдение|предложение)\s*"+_NUMBER, clean):
        return ("ambiguous", 0)
    return None


def handle(desk, update, message, text, analyzer):
    if not authenticated(desk.settings, message) or not text.strip() or text.startswith("/"):
        return False
    if any(message.get(k) for k in ("photo", "document", "voice", "video", "audio", "animation", "sticker")):
        return False
    reply = message.get("reply_to_message") or {}
    origin = _outgoing(desk, reply.get("message_id"))
    card = _CARD.fullmatch(origin["event_key"]) if origin else None
    edit = _EDIT.fullmatch(origin["event_key"]) if origin else None
    if edit:
        with desk.store.conn:
            if desk.store.record_update(update):
                row = _candidate(desk, int(edit[1]))
                if row is None or row["status"] != "pending":
                    _send(desk, update, "Наблюдение уже рассмотрено или отсутствует.")
                else:
                    _preview(desk, update, row, text)
        return True
    parsed = _parse(text, int(card[1]) if card else None)
    if parsed is None:
        return False
    with desk.store.conn:
        if not desk.store.record_update(update):
            return True
        action, number = parsed
        if action == "list":
            _send(desk, update, inbox(desk, analyzer, str(update)))
        elif action == "refresh":
            _send(desk, update, inbox(desk, analyzer, str(update), refresh=True))
        elif action == "ambiguous":
            _send(desk, update, "Уточни номер и решение или ответь на карточку: «утверждаю», «отклони», «уточни», «источник». Ничего не изменено.")
        else:
            _perform(desk, update, number, action)
    return True
