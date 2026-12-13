"""Opt-in internal dialogue and source-threaded, human-confirmed task suggestions.

No external integrations or authoritative business actions are exposed here.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from .multichat import observation_text

if TYPE_CHECKING:
    from .ai import Finding
    from .core import Settings, Store
    from .manager import Manager


log = logging.getLogger(__name__)
_DIRECT_NAME = re.compile(r"(?<!\w)джек(?!\w)", re.IGNORECASE)
_DIRECTIVE = re.compile(
    r"\b(?:проверь|проверьте|проверить|подготовь|подготовьте|подготовить|"
    r"сделай|сделайте|сделать|поручи|поручили|поручаю|поручить|нужно|надо|"
    r"закажи|заказать|отправь|отправить|организуй|организовать|"
    r"разберись|разобраться|назначь|назначить|собери|собрать|"
    r"исправь|исправить|возьми|займись|проследи|проконтролируй|"
    r"уточни|свяжись|выясни|позвони|добавь|запиши|забери|"
    r"ответственный|отвечаешь)\b|\bна\s+тебе\b", re.IGNORECASE,
)
_STOP = re.compile(r"^\s*(?:джек[,! ]*)?(?:стоп|замолчи|хватит|отбой)\s*[.!]*$", re.IGNORECASE)
_STRATEGY_CONTINUATION = re.compile(
    r"\?|\b(?:другой\s+вопрос|другая\s+тема|новая\s+тема|сменим\s+тему|переключимся|а\s+если|что\s+если|почему|согласен|не\s+согласен|возраж\w*|"
    r"предлагаю|давай|может|вариант|альтернатив\w*|плюс\w*|минус\w*|"
    r"риск\w*|как\s+думаете|что\s+думаете|сравни|обоснуй)\b", re.IGNORECASE,
)
_MAX_REPLIES_PER_HOUR = 24
_MAX_MODEL_CHECKS_PER_HOUR = 60
_MAX_SUGGESTIONS_PER_DAY = 15


class DialogueDesk:
    """One TTL-bounded topic per explicitly enabled internal chat."""

    def __init__(self, settings: "Settings", store: "Store") -> None:
        self.settings = settings
        self.store = store
        store.conn.executescript("""
            CREATE TABLE IF NOT EXISTS dialogue_sessions (
                chat_id INTEGER PRIMARY KEY,
                topic TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS dialogue_sends (
                update_id INTEGER PRIMARY KEY,
                chat_id INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_dialogue_sends_chat_time
                ON dialogue_sends(chat_id,created_at);
            CREATE TABLE IF NOT EXISTS dialogue_checks (
                update_id INTEGER PRIMARY KEY,
                chat_id INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_dialogue_checks_chat_time
                ON dialogue_checks(chat_id,created_at);
            CREATE TABLE IF NOT EXISTS task_proposals (
                item_id INTEGER PRIMARY KEY REFERENCES work_items(id),
                outgoing_id INTEGER NOT NULL UNIQUE REFERENCES outgoing(id),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
        """)

    def _direct(self, text: str, message: dict) -> bool:
        username = re.escape(self.settings.bot_username.lstrip("@"))
        mention = bool(re.search(r"(?<!\w)@" + username + r"\b", text, re.IGNORECASE))
        reply = message.get("reply_to_message")
        sender = reply.get("from") if isinstance(reply, dict) else None
        bot_reply = (isinstance(sender, dict) and sender.get("is_bot") is True
                     and str(sender.get("username", "")).casefold()
                     == self.settings.bot_username.lstrip("@").casefold())
        return bool(_DIRECT_NAME.search(text) or mention or bot_reply)

    def respond(self, *, update_id: int, role: str, chat_id: int, message_id: int,
                message: dict, text: str, analyzer: object) -> None:
        if (not self.settings.multichat_enabled or not self.settings.sending_enabled
                or not self.settings.dialogue_enabled
                or chat_id not in self.settings.dialogue_chat_ids
                or role not in {"operations", "strategy", "staff", "dealer"}):
            return
        direct = self._direct(text, message)
        if _STOP.fullmatch(text):
            self.store.conn.execute("DELETE FROM dialogue_sessions WHERE chat_id=?", (chat_id,))
            return
        session = self.store.conn.execute(
            "SELECT topic FROM dialogue_sessions WHERE chat_id=? "
            "AND updated_at >= datetime('now','-30 minutes')", (chat_id,),
        ).fetchone()
        if not direct:
            # Work chats are opt-in, not an invitation to comment on every
            # follow-up. Only Express keeps a conversational thread, and even
            # there only a question, objection or proposal warrants a model call.
            if session is None or role != "strategy" or not _STRATEGY_CONTINUATION.search(text):
                return
        model = getattr(analyzer, "dialogue_turn", None)
        if not callable(model):
            return  # Offline/rule analyzer has no generative capability.
        checks = self.store.conn.execute(
            "SELECT COUNT(*) FROM dialogue_checks WHERE chat_id=? "
            "AND created_at >= datetime('now','-1 hour')", (chat_id,),
        ).fetchone()[0]
        if checks >= _MAX_MODEL_CHECKS_PER_HOUR:
            return
        self.store.conn.execute(
            "INSERT OR IGNORE INTO dialogue_checks(update_id,chat_id) VALUES(?,?)",
            (update_id, chat_id),
        )
        # Current conversation plus scoped retrieval; never cross-chat context.
        history = self.store.conn.execute(
            "SELECT sender_id,body,message_id FROM observations WHERE chat_id=? "
            "ORDER BY id DESC LIMIT 12", (chat_id,),
        ).fetchall()
        context = "\n".join(f"{row['sender_id']}: {row['body'][:450]}"
                            for row in reversed(history))[:4000]
        memory = getattr(self, "memory", None)
        if memory is not None:
            sender_id = (message.get("from") or {}).get("id")
            if type(sender_id) is int:
                context = memory.context(chat_id, sender_id, text, history)
                if direct:
                    who = memory.who(chat_id, sender_id, text)
                    if who:
                        sent = self.store.conn.execute("SELECT COUNT(*) FROM dialogue_sends WHERE chat_id=? AND created_at>=datetime('now','-1 hour')",(chat_id,)).fetchone()[0]
                        if sent < _MAX_REPLIES_PER_HOUR:
                            self.store.queue(f"dialogue:{update_id}",chat_id,who,reply_to=message_id)
                            self.store.conn.execute("INSERT OR IGNORE INTO dialogue_sends(update_id,chat_id) VALUES(?,?)",(update_id,chat_id))
                        return
        topic = str(session["topic"]) if session is not None else ""
        try:
            decision = model(role=role, topic=topic, message=observation_text(text)[:1200],
                             context=context, direct=direct)
        except Exception as exc:
            log.warning("Dialogue model failed: %s", type(exc).__name__)
            return
        if not isinstance(decision, dict):
            return
        if not direct and decision.get("same_topic") is not True:
            self.store.conn.execute("DELETE FROM dialogue_sessions WHERE chat_id=?", (chat_id,))
            return
        new_topic = str(decision.get("topic") or topic).strip()[:140]
        if not new_topic:
            return
        self.store.conn.execute(
            "INSERT INTO dialogue_sessions(chat_id,topic,updated_at) "
            "VALUES(?,?,CURRENT_TIMESTAMP) ON CONFLICT(chat_id) DO UPDATE SET "
            "topic=excluded.topic,updated_at=CURRENT_TIMESTAMP", (chat_id, new_topic),
        )
        reply = str(decision.get("reply", "")).strip()
        if (decision.get("should_reply") is not True or not 5 <= len(reply) <= 1200
                or any(ord(char) < 32 and char not in '\n\t' for char in reply)):
            return
        already_sent = self.store.conn.execute(
            "SELECT COUNT(*) FROM dialogue_sends WHERE chat_id=? "
            "AND created_at >= datetime('now','-1 hour')", (chat_id,),
        ).fetchone()[0]
        if already_sent >= _MAX_REPLIES_PER_HOUR:
            return
        self.store.queue(f"dialogue:{update_id}", chat_id, reply, reply_to=message_id)
        self.store.conn.execute(
            "INSERT OR IGNORE INTO dialogue_sends(update_id,chat_id) VALUES(?,?)",
            (update_id, chat_id),
        )

    @staticmethod
    def _task_intent(text):
        from .task_admission import explicit_action
        return explicit_action(text)

    def suggest(self, *, item_id: int, role: str, chat_id: int, message_id: int,
                text: str, finding: "Finding") -> bool:
        if (not self.settings.multichat_enabled or not self.settings.sending_enabled
                or not self.settings.management_enabled
                or not self.settings.task_suggestions_enabled
                or chat_id not in self.settings.task_suggestion_chat_ids
                or role != "operations" or not finding.actionable
                or not self._task_intent(text)):
            return False
        count = self.store.conn.execute(
            "SELECT COUNT(*) FROM task_proposals WHERE "
            "created_at >= datetime('now','-1 day')",
        ).fetchone()[0]
        if count >= _MAX_SUGGESTIONS_PER_DAY:
            return False
        buttons = {"inline_keyboard": [
            [{"text": "✅ Артёму", "callback_data": f"hj:task:artem:{item_id}"},
             {"text": "✅ Илье", "callback_data": f"hj:task:ilya:{item_id}"}],
            [{"text": "❌ Не задача", "callback_data": f"hj:task:dismiss:{item_id}"}],
        ]}
        staff=getattr(self,"staff",None)
        from .staff_v14 import compact
        if compact() and staff and staff.active():
            buttons={"inline_keyboard":staff.roster_buttons(item_id,proposal=True)+[[{"text":"❌ Не задача","callback_data":f"hj:task:dismiss:{item_id}"}]]}
        outgoing_id = self.store.queue(
            f"task-proposal:{item_id}", chat_id,
            f"📌 Похоже на поручение: {finding.summary[:230]}\n" +
            ("Выбери исполнителя или смену." if compact() and staff and staff.active() else "Зафиксировать как задачу для Артёма или Ильи?"),
            reply_to=message_id, markup=buttons,
        )
        self.store.conn.execute(
            "INSERT OR IGNORE INTO task_proposals(item_id,outgoing_id) VALUES(?,?)",
            (item_id, outgoing_id),
        )
        return True

    def decide(self, *, update_id: int, callback: dict, manager: "Manager") -> bool:
        data = callback.get("data")
        if not isinstance(data, str):
            return False
        match = re.fullmatch(r"hj:task:(artem|ilya|dismiss|shift|claimshift|u[1-9][0-9]{0,15}):([1-9][0-9]{0,8})", data)
        if match is None:
            return False
        source = callback.get("from") or {}
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        if not (isinstance(source, dict) and isinstance(message, dict)
                and isinstance(chat, dict) and source.get("is_bot") is not True
                and type(source.get("id")) is int
                and source["id"] in self.settings.task_approver_user_ids
                | {self.settings.owner_user_id}
                and chat.get("type") in {"supergroup", "group"}
                and type(chat.get("id")) is int
                and chat["id"] in self.settings.task_suggestion_chat_ids
                and self.settings.task_suggestions_enabled
                and self.settings.management_enabled
                and self.settings.sending_enabled and self.settings.multichat_enabled):
            return True  # known callback, but not authorized
        item_id = int(match.group(2))
        row = self.store.conn.execute(
            "SELECT w.source_chat_id,w.source_type,w.status,o.sent_message_id,p.outgoing_id "
            "FROM task_proposals p JOIN work_items w ON w.id=p.item_id "
            "JOIN outgoing o ON o.id=p.outgoing_id WHERE p.item_id=?", (item_id,),
        ).fetchone()
        if (row is None or row["source_chat_id"] != chat["id"]
                or row["source_type"] != "operations"
                or row["sent_message_id"] is None
                or row["sent_message_id"] != message.get("message_id")):
            return True
        if not self.store.record_update(update_id) or row["status"] != "pending":
            return True
        action = match.group(1)
        actor = source["id"]
        from .staff_v14 import compact
        staff=getattr(self,"staff",None)
        if compact() and staff and staff.active():
            if action=="dismiss":
                if self.store.review(item_id,"pending","rejected",actor):
                    if staff.task(item_id) is None: staff.assign(item_id,None,actor,False)
                    staff.adopt_proposal(item_id,chat["id"],row["outgoing_id"])
                return True
            uid=staff.team().get(action) if action in {"artem","ilya"} else int(action[1:]) if action.startswith("u") else None
            if action not in {"shift","claimshift"} and uid not in staff.team().values():return True
            if self.store.review(item_id,"pending","approved",actor):
                if action in {"shift","claimshift"}: staff.assign_shift(item_id,actor,"auto" if action=="shift" else "claim")
                else: staff.assign(item_id,uid,actor)
                staff.sync()
                staff.adopt_proposal(item_id,chat["id"],row["outgoing_id"])
            return True
        if action not in {"artem","ilya","dismiss"}: return True
        if action == "dismiss":
            if self.store.review(item_id, "pending", "rejected", actor):
                self.store.queue(f"task-decision:{item_id}", chat["id"],
                                 f"Задача #{item_id} отклонена по решению участника.",
                                 reply_to=message["message_id"])
            return True
        assignee = "Артём" if action == "artem" else "Илья"
        if self.store.review(item_id, "pending", "approved", actor):
            self.store.conn.execute(
                "INSERT INTO task_details(item_id,assignee) VALUES(?,?) "
                "ON CONFLICT(item_id) DO UPDATE SET assignee=excluded.assignee,"
                "updated_at=CURRENT_TIMESTAMP", (item_id, assignee),
            )
            manager._history(item_id, "assigned_via_proposal", actor, assignee)
            self.store.queue(f"task-decision:{item_id}", chat["id"],
                             f"✅ Задача #{item_id} зафиксирована. Ответственный — {assignee}.",
                             reply_to=message["message_id"])
        return True
