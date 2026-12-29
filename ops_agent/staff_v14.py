"""R1.4: human-confirmed task operations, actual attendance and private learning.

The existing work_items/task_details rows remain canonical. No iiko write access.
The verified owner enables this module with /team_setup; employee IDs stay in SQLite.
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone

from .ai import Finding
from . import shift_language as language
from .manager import MSK, as_utc, _show_date
from .multichat import observation_text

log = logging.getLogger(__name__)
NAMES = {"artem": "Артём", "ilya": "Илья"}
KEY = re.compile(r"^[A-Za-zА-Яа-яЁё0-9_-]{2,45}$")
ARRIVAL = re.compile(r"^(?:я\s+)?(?:уже\s+)?(?:на месте|на работе|на смене|в клубе|приш[её]л(?: на работу)?|явился(?: на работу)?|вышел на смену)(?:\s*[.!✅]|\s*$|\s*,)", re.I)
LATE = re.compile(r"\b(?:опаздываю|задерживаюсь|буду|подъеду|приеду|еду)\b", re.I)
ETA = re.compile(r"(?:через\s+\d{1,3}\s*(?:мин(?:ут[уы]?)?|час(?:а|ов)?)|(?:в|к)\s+\d{1,2}[:.]\d{2})", re.I)
EXPLICIT_ARRIVAL_CLOCK = re.compile(r"^(?:джек[, !:]+\s*)?(?:я\s+)?(?:уже\s+)?(?:приш[её]л(?:\s+на\s+работу)?|приехал(?:\s+в\s+клуб)?|на\s+месте\s+с|на\s+смене\s+с)\s*[,:\-–—]?\s*(?:в\s+)?(\d{1,2})[:.;](\d{2})[.!✅ ]*$",re.I)
# Explicit completed-arrival declarations accept the clock before or after the verb.
# Keep the same two capture groups for the live and archived recovery paths.
CLOCK_FIRST_ARRIVAL = re.compile(r"^(?:джек[, !:]+\s*)?(?:я\s+)?(?:уже\s+)?(?:в\s+)?(\d{1,2})[:.;](\d{2})\s*[,:\-–—]?\s+(?:я\s+)?(?:уже\s+)?(?:приш[её]л(?:\s+на\s+работу|\s+в\s+клуб)?|приехал(?:\s+в\s+клуб)?|на\s+месте|на\s+смене|в\s+клубе)[.!✅ ]*$",re.I)

def explicit_arrival_clock(text):
    return EXPLICIT_ARRIVAL_CLOCK.fullmatch(text.strip()) or CLOCK_FIRST_ARRIVAL.fullmatch(text.strip())

LATE_EXPLICIT = re.compile(r"\b(?:опоздаю|опаздываю|задержусь|задерживаюсь|в пути|(?:еду|приеду|подъеду|буду)\s+(?:в клуб|на работу|на месте|на смене))\b",re.I)
LATE_CLOCK = re.compile(r"\b(до|к|в)\s*(\d{1,2})[:.;](\d{2})\b",re.I)
DIRECT_RUDENESS = re.compile(r"^(?:джек[, !:]+\s*)?(?:я\s+)?(?:уже\s+)?(?:сказал(?:а)?|говорил(?:а)?|писал(?:а)?|написал(?:а)?)\s+(?:же\s+)?тебе\s+(?:же\s+)?бля(?:ть)?[.! ]*$|^(?:джек[, !:]+\s*)?(?:ты\s+)?(?:тупой|дебил|идиот|долбо[её]б|мудак)[.!? ]*$|^(?:джек[, !:]+\s*)?(?:иди|пош[её]л)\s+(?:нахуй|на хуй)[.! ]*$",re.I)
LEAVE = re.compile(r"^(?:я\s+)?(?:смену закончил|уш[её]л со смены|уш[её]л домой)[.! ]*$", re.I)


def clean(value, size=1000):
    return observation_text(str(value)).strip()[:size]


def esc(value):
    return html.escape(str(value), quote=True)


def bounded_html(value):
    if len(value) <= 3750:
        return value
    plain = html.unescape(re.sub(r"<[^>]*>", "", value))
    return esc(plain[:600]) + "…"


def _button(text, data):
    return {"text": text, "callback_data": data}


def _markup(*rows):
    return {"inline_keyboard": list(rows)}


def _ids(db):
    return {r["role"]: int(r["user_id"]) for r in db.execute("SELECT role,user_id FROM r14_team")}


def task_groups(settings):
    # STAFF is explicitly configured, not every legacy operational/test group.
    return settings.task_suggestion_chat_ids | settings.staff_chat_ids


def compact():
    return os.getenv('HJOPS_STAFF_COMPACT_ENABLED')=='true'


def enabled(settings, db):
    return (settings.management_enabled and settings.multichat_enabled
            and bool(settings.task_suggestion_chat_ids) and {'artem','ilya'} <= set(_ids(db)))


def managers(settings):
    return {settings.owner_user_id} | set(settings.task_approver_user_ids)


def ready(db, user):
    return db.execute("SELECT 1 FROM r14_private WHERE user_id=?", (user,)).fetchone() is not None


RETIRED_CARD = "Карточка перенесена в чат постановки задачи."

def task_origin(settings, db, item):
    """Original chat and actual author, never the latest approver/assignee."""
    saved=db.execute("SELECT chat_id,author_id FROM r14_origins WHERE item_id=?",(item["id"],)).fetchone()
    if saved: return saved[0],saved[1]
    chat=item["source_chat_id"]
    author=None
    if item["source_type"]=="r14":
        # Old R1.4 private creation stored owner as source even for Stas.
        row=db.execute("SELECT actor_user_id FROM task_history WHERE item_id=? AND action='r14_assignment' ORDER BY id LIMIT 1",(item["id"],)).fetchone()
        if row and row[0] in managers(settings):
            author=row[0];chat=author
    elif chat in task_groups(settings):
        row=db.execute("SELECT sender_id FROM observations WHERE chat_id=? AND message_id=?",(chat,item["source_message_id"])).fetchone()
        if row and type(row[0]) is int and row[0]>0: author=row[0]
    return chat,author

def author_dm(settings,db,item):
    _,author=task_origin(settings,db,item)
    if author is None: return None
    if author==settings.owner_user_id: return author
    if author in (managers(settings)|set(_ids(db).values())) and ready(db,author):
        return author
    return None

def authorize_outgoing(settings, store, row):
    """Separate fail-closed R1.4 delivery policy. Never authorizes iiko/public writes."""
    db = store.conn
    target = int(row["target_chat_id"])
    key = str(row["event_key"])
    if not key.startswith("r14:") or not settings.sending_enabled:
        return False
    try:
        if not enabled(settings, db):
            return False
        # Reports and their proof can go only to source group and/or verified
        # original author. Old queued review copies fail the same check.
        report=re.fullmatch(r"r14:(review|proof|origin_report):(\d+):(-?\d+):(-?\d+)",key)
        if report:
            item=store.get_item(int(report[2]))
            if not item or target!=int(report[4]): return False
            source,_=task_origin(settings,db,item)
            if report[1]=="review":
                return target==author_dm(settings,db,item)
            if report[1]=="origin_report":
                return target==source and target in task_groups(settings)
            return (target==source and target in task_groups(settings)) or target==author_dm(settings,db,item)
        if key.startswith("r14:owner-progress:"):
            match=re.fullmatch(r"r14:owner-progress:(\d+):[a-z_]+:[0-9a-f]{24}",key)
            item=store.get_item(int(match[1])) if match else None
            if not compact() or not item or target!=settings.owner_user_id:return False
            source,author=task_origin(settings,db,item)
            return source in task_groups(settings) and author==target
        if key.startswith(("r14:review:","r14:proof:","r14:origin_report:")):
            return False
        card=re.fullmatch(r"r14:(edit:)?card:(-?\d+):(\d+):\d+",key)
        if card:
            item=store.get_item(int(card[3]))
            if not item or target!=int(card[2]) or target not in task_groups(settings): return False
            source,_=task_origin(settings,db,item)
            return target==source or (bool(card[1]) and row["text"]==RETIRED_CARD and not row["reply_markup_json"])
        if target in task_groups(settings):
            return key.startswith(("r14:card:", "r14:board:", "r14:edit:", "r14:group:",
                                   "r14:attendance:", "r14:prompt:"))
        return target == settings.owner_user_id or (
            target in (set(_ids(db).values()) | managers(settings)) and ready(db, target))
    except Exception:
        return False


class StaffDesk:
    def __init__(self, settings, store, manager, analyzer):
        self.s, self.store, self.manager, self.analyzer = settings, store, manager, analyzer
        self.db = store.conn
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS r14_team(role TEXT PRIMARY KEY, user_id INTEGER UNIQUE NOT NULL);
        CREATE TABLE IF NOT EXISTS r14_private(user_id INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS r14_team_names(user_id INTEGER PRIMARY KEY,name TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS r14_shift_mode(item_id INTEGER PRIMARY KEY,mode TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS r14_card_inputs(user_id INTEGER,chat_id INTEGER,item_id INTEGER,anchor INTEGER,action TEXT,
          revision INTEGER,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(user_id,chat_id,item_id));
        CREATE TABLE IF NOT EXISTS r14_attendance_query(user_id INTEGER,chat_id INTEGER,day TEXT,prompt_id INTEGER,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(user_id,chat_id));
        CREATE TABLE IF NOT EXISTS r14_shift_sources(
          day TEXT NOT NULL, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
          sender_id INTEGER NOT NULL, source TEXT NOT NULL, person TEXT NOT NULL,
          state TEXT NOT NULL, time_label TEXT NOT NULL, observed_at TEXT NOT NULL,
          PRIMARY KEY(day,chat_id,message_id,source,person));
        CREATE TABLE IF NOT EXISTS r14_arrivals(day TEXT,user_id INTEGER,clock TEXT,confirmed_at TEXT,PRIMARY KEY(day,user_id));
        CREATE TABLE IF NOT EXISTS r14_compact_notice(key TEXT PRIMARY KEY,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS r14_task_comments(item_id INTEGER PRIMARY KEY,revision INTEGER NOT NULL,body TEXT NOT NULL,
            sender INTEGER NOT NULL,update_id INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS r14_assign_menus(item_id INTEGER,actor INTEGER,revision INTEGER NOT NULL,outgoing_id INTEGER NOT NULL,
            PRIMARY KEY(item_id,actor));
        CREATE TABLE IF NOT EXISTS r14_attendance(
          day TEXT NOT NULL,user_id INTEGER NOT NULL,status TEXT NOT NULL,eta TEXT NOT NULL DEFAULT '',
          updated_at TEXT NOT NULL, PRIMARY KEY(day,user_id));
        CREATE TABLE IF NOT EXISTS r14_tasks(
          item_id INTEGER PRIMARY KEY REFERENCES work_items(id), user_id INTEGER,
          personal INTEGER NOT NULL DEFAULT 0, assigned_by INTEGER,
          accepted_at TEXT, issue TEXT NOT NULL DEFAULT '', request_due TEXT NOT NULL DEFAULT '',
          revision INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS r14_inputs(
          user_id INTEGER NOT NULL,chat_id INTEGER NOT NULL,item_id INTEGER NOT NULL,
          action TEXT NOT NULL,prompt_id INTEGER NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          PRIMARY KEY(user_id,chat_id));
        CREATE TABLE IF NOT EXISTS r14_proofs(
          item_id INTEGER PRIMARY KEY,file_id TEXT NOT NULL,reported_by INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS r14_photo_outbox(outgoing_id INTEGER PRIMARY KEY,file_id TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS r14_render(
          kind TEXT NOT NULL,chat_id INTEGER NOT NULL,item_id INTEGER NOT NULL,
          version INTEGER NOT NULL,signature TEXT NOT NULL,base_id INTEGER,
          PRIMARY KEY(kind,chat_id,item_id));
        CREATE TABLE IF NOT EXISTS r14_training(
          id INTEGER PRIMARY KEY AUTOINCREMENT,key TEXT NOT NULL,value TEXT NOT NULL,action TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'pending',created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS r14_dialogue(
          id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,question TEXT NOT NULL,
          answer TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS r14_repeat(
          id INTEGER PRIMARY KEY AUTOINCREMENT,cadence TEXT NOT NULL,clock TEXT NOT NULL,
          role TEXT NOT NULL,summary TEXT NOT NULL,creator INTEGER NOT NULL,active INTEGER NOT NULL DEFAULT 1,
          start_day TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS r14_occurrences(
          repeat_id INTEGER NOT NULL,day TEXT NOT NULL,item_id INTEGER NOT NULL,
          PRIMARY KEY(repeat_id,day));
        CREATE TABLE IF NOT EXISTS r14_origins(
          item_id INTEGER PRIMARY KEY,chat_id INTEGER NOT NULL,author_id INTEGER);
        CREATE TABLE IF NOT EXISTS r14_scope_migration(version INTEGER PRIMARY KEY);
        """)
        from .group_workflows import schema as group_schema
        group_schema(self.db)
        if not self.db.execute("SELECT 1 FROM r14_scope_migration WHERE version=1").fetchone():
            with self.db:
                # Do not deliver old mirrored cards/boards, stale report prompts
                # or previously queued cross-chat reminders after upgrade.
                self.db.execute("""UPDATE outgoing SET sent_at=CURRENT_TIMESTAMP
                    WHERE sent_at IS NULL AND (event_key GLOB 'r14:card:*'
                    OR event_key GLOB 'r14:board:-*' OR event_key GLOB 'r14:edit:card:*'
                    OR event_key GLOB 'r14:edit:board:*' OR event_key GLOB 'r14:group:reminder:*'
                    OR event_key GLOB 'r14:group:[0-9]*' OR event_key GLOB 'r14:prompt:*'
                    OR event_key GLOB 'r14:private:overdue:*' OR event_key GLOB 'r14:private:handoff:*')""")
                self.db.execute("UPDATE r14_render SET signature=''")
                self.db.execute("INSERT INTO r14_scope_migration VALUES(1)")

    def remember_origin(self,item_id,chat,author):
        self.db.execute("INSERT OR IGNORE INTO r14_origins VALUES(?,?,?)",(item_id,chat,author))

    def origin(self,item):
        return task_origin(self.s,self.db,item)

    def author(self,item):
        return author_dm(self.s,self.db,item)

    def active(self):
        return enabled(self.s, self.db)

    def team(self):
        return _ids(self.db)

    def role(self, user_id):
        return next((r for r, u in self.team().items() if u == user_id), "")

    def name(self, user_id):
        if not user_id: return "Не назначен"
        role=self.role(user_id)
        if role in NAMES: return NAMES[role]
        row=self.db.execute("SELECT name FROM r14_team_names WHERE user_id=?",(user_id,)).fetchone()
        return row[0] if role and row else "Не назначен"

    def mention(self, user_id):
        return f'<a href="tg://user?id={int(user_id)}">{esc(self.name(user_id))}</a>' if self.role(user_id) else "Ответственный"

    def queue(self, key, target, text, markup=None, reply=None, raw=False):
        if not self.s.sending_enabled:
            return 0
        return self.store.queue("r14:" + key, target, bounded_html(text if raw else esc(text)),
                                reply_to=reply, markup=markup)

    def setup(self, text):
        parts = text.split()
        if len(parts) != 3 or not all(p.isdecimal() for p in parts[1:]):
            return "Формат: /team_setup ID_АРТЁМА ID_ИЛЬИ"
        a, b = map(int, parts[1:])
        if not (0 < a < 2**53 and 0 < b < 2**53) or a == b or {a,b} & managers(self.s):
            return "ID должны быть разными положительными ID сотрудников, не руководителей."
        if not (self.s.management_enabled and self.s.multichat_enabled and self.s.task_suggestion_chat_ids):
            return "Сначала нужен явно настроенный рабочий STAFF и режим управления."
        old = self.team()
        if old and (old.get("artem")!=a or old.get("ilya")!=b):
            return "Справочник уже настроен. Замена ID требует отдельной проверенной миграции."
        self.db.executemany("INSERT OR IGNORE INTO r14_team(role,user_id) VALUES(?,?)",
                            (("artem",a),("ilya",b)))
        return "Команда настроена. Артём и Илья: оба могут вести смену одни. Для личных задач каждый открывает бота и нажимает /start."

    def attendance(self, now=None):
        day = (now or datetime.now(timezone.utc)).astimezone(MSK).date().isoformat()
        return {r["user_id"]: (r["status"],r["eta"]) for r in self.db.execute(
            "SELECT user_id,status,eta FROM r14_attendance WHERE day=?", (day,))}

    def shift_sources(self, now=None):
        day = (now or datetime.now(timezone.utc)).astimezone(MSK).date().isoformat()
        chats = sorted(self.s.task_suggestion_chat_ids)
        if not chats:
            return []
        marks = ",".join("?" for _ in chats)
        return [dict(row) for row in self.db.execute(f"""
            SELECT * FROM r14_shift_sources WHERE day=? AND chat_id IN ({marks})
            ORDER BY observed_at DESC, message_id DESC, person LIMIT 24""", (day, *chats))]

    def _source(self, message, chat, sender, source, person, state, when, now):
        local = now.astimezone(MSK)
        cutoff = (local.date() - timedelta(days=30)).isoformat()
        self.db.execute("DELETE FROM r14_shift_sources WHERE day<?", (cutoff,))
        self.db.execute("""INSERT OR IGNORE INTO r14_shift_sources
            VALUES(?,?,?,?,?,?,?,?,?)""", (local.date().isoformat(), chat, message["message_id"],
            sender, source, person, state, when, local.isoformat()))

    def shift_text(self, now=None, *, include_sources=False):
        from .operational_context import local_now, attendance_evidence
        now = local_now(now)
        status = self.attendance(now)
        labels = {"present":"на месте","late":"в пути/опаздывает","left":"смену закончил"}
        missing = ("ожидается подтверждение к 14:00 МСК" if attendance_evidence(None,now)["phase"]=="before_control" else "не подтвердил присутствие")
        summary = "Смена (фактические сообщения):\n" + "\n".join(
            f"{self.name(uid)}: {labels.get(status.get(uid, ('',''))[0], missing)}"
            + (f", {status[uid][1]}" if uid in status and status[uid][1] else "")
            + self.arrival_label(uid,now) for role,uid in self.team().items())

        if include_sources:
            lines = []
            for row in self.shift_sources(now):
                own = row["source"] == "self"
                if own and not row["time_label"].startswith(("около ", "примерно ", "к ")):
                    continue
                by = {"self":"лично", "manager_report":"руководитель",
                      "peer_report":"коллега"}[row["source"]]
                state = "на месте" if row["state"] == "present" else "в пути или задерживается"
                lines.append(f'{row["person"]} — {state} {row["time_label"]} ({by}, №{row["message_id"]})')
            if lines:
                summary += "\nДополнительные сведения. Чужие сообщения не подтверждают личную явку.\n" + "\n".join(lines[:12])
        return summary

    def arrival_label(self,user,now=None):
        day=(now or datetime.now(timezone.utc)).astimezone(MSK).date().isoformat()
        row=self.db.execute("SELECT clock FROM r14_arrivals WHERE day=? AND user_id=?",(day,user)).fetchone()
        return f", прибытие {row[0]} МСК (со слов сотрудника)" if row else ""

    def _confirm_clock(self, update, message, chat, sender, report, local, prompt=None):
        from .agent_workflows import enabled as local_intents_enabled
        if not self.store.record_update(update):
            return True
        day = local.date().isoformat()
        h, m = map(int, report.clock.split(":"))
        if h>23 or m>59 or (h,m)>(local.hour,local.minute):
            self.queue(f"attendance:invalid:{update}",chat,"Укажи фактическое время прибытия сегодня.",
                       reply=message["message_id"])
            return True
        if self.attendance(local).get(sender,("",))[0]=="left":
            return True
        exact = report.prep not in {"к","около","примерно в"}
        prior = self.db.execute("SELECT clock FROM r14_arrivals WHERE day=? AND user_id=?", (day,sender)).fetchone()
        if prior and exact and prior[0]!=report.clock:
            self.queue(f"attendance:correction:{update}",chat,
                       f"Уже записано {prior[0]} МСК. Для изменения нужно уточнение руководителя.",reply=message["message_id"])
            return True
        self.mark_attendance(sender,"На смене",local)
        if exact:
            self.db.execute("INSERT OR REPLACE INTO r14_arrivals VALUES(?,?,?,?)",
                            (day,sender,report.clock,local.astimezone(timezone.utc).isoformat()))
        self._source(message,chat,sender,"self",self.name(sender),"present",report.when,local)
        self.db.execute("DELETE FROM r14_attendance_query WHERE user_id=?",(sender,))
        note = f"{self.name(sender)}, явка подтверждена {report.when} МСК (со слов сотрудника)."
        if prompt:
            self.queue(f"edit:attendance:{sender}:{update}",chat,note,reply=prompt)
        elif local_intents_enabled():
            self.queue(f"attendance:present:{update}",chat,note,reply=message["message_id"])
        self.sync(local)
        return True

    def clarify_attendance(self,update,message,chat,sender,text,now=None):
        if not compact() or not self.s.sending_enabled or not language.trusted(message): return False
        now=now or datetime.now(timezone.utc)
        day=now.astimezone(MSK).date().isoformat()
        q=self.db.execute("""SELECT q.*,o.sent_message_id FROM r14_attendance_query q JOIN outgoing o ON o.id=q.prompt_id
            WHERE q.user_id=? AND q.chat_id=? AND q.day=? AND q.created_at>=datetime('now','-30 minutes')""",(sender,chat,day)).fetchone()
        reply=(message.get("reply_to_message") or {}).get("message_id")
        value=text.strip()
        from .agent_workflows import enabled as local_intents_enabled
        if local_intents_enabled():
            clock = explicit_arrival_clock(value)
            if clock:
                h,m = map(int,clock.groups())
                report = language.Report(True, (), "present", "в", f"{h:02}:{m:02}")
                return self._confirm_clock(update,message,chat,sender,report,now.astimezone(MSK))
        if q:
            anchored=bool(q["sent_message_id"] and reply==q["sent_message_id"])
            positive=re.fullmatch(r"(?:да[,! .]+)?(?:приш[её]л\s+)?(?:в\s+)?(\d{1,2})[:.](\d{2})[.! ]*",value,re.I)
            standalone = not reply and q["sent_message_id"] and (
                positive or re.fullmatch(r"(?:да|нет)[.! ]*",value,re.I))
            if anchored or standalone:
                if positive:
                    h,m = map(int,positive.groups())
                    report = language.Report(True, (), "present", "в", f"{h:02}:{m:02}")
                    return self._confirm_clock(update,message,chat,sender,report,now.astimezone(MSK),q["sent_message_id"])
                if re.match(r"^нет\b",value,re.I):
                    if self.store.record_update(update):
                        self.db.execute("DELETE FROM r14_attendance_query WHERE user_id=? AND chat_id=?",(sender,chat))
                        if q["sent_message_id"]: self.queue(f"edit:attendance:{sender}:{update}",chat,"Явка не подтверждена.",reply=q["sent_message_id"])
                    return True
                if re.fullmatch(r"да[.! ]*",value,re.I):
                    if self.store.record_update(update):
                        self.queue(f"attendance:clock:{update}",chat,"Во сколько пришёл? Ответь «Да, в ЧЧ:ММ».",reply=message["message_id"])
                    return True
        from .agent_workflows import enabled as local_intents_enabled
        from .agent_intents import short_arrival
        if local_intents_enabled() and short_arrival(value):
            if any(message.get(k) for k in ("forward_origin","forward_date","forward_from","forward_from_chat","is_automatic_forward","via_bot","sender_chat")) or (message.get("from") or {}).get("is_bot"):
                return False
            if self.attendance(now).get(sender,("",""))[0]=="present":
                return False
            local=now.astimezone(MSK)
            # Only a delivered, same-chat, same-day question from JACK can
            # turn this ambiguous phrase into direct employee confirmation.
            anchored=False
            if reply:
                anchor=self.db.execute("SELECT event_key FROM outgoing WHERE target_chat_id=? AND sent_message_id=? AND sent_at>=datetime('now','-2 hours') ORDER BY id DESC LIMIT 1",(chat,reply)).fetchone()
                anchored=bool(anchor and str(anchor[0])==f"r14:attendance:ask:{chat}:{day}")
                if not anchored:return False
            if anchored:
                if self.store.record_update(update):
                    self.mark_attendance(sender,"На смене",now)
                    self._source(message,chat,sender,"self",self.name(sender),"present","",local)
                    self.db.execute("DELETE FROM r14_attendance_query WHERE user_id=?",(sender,))
                    self.queue(f"attendance:present:{update}",chat,f"{self.name(sender)}: явка подтверждена со слов сотрудника ({local:%H:%M} МСК — время сообщения, не время прибытия).",reply=message["message_id"])
                    self.sync(now)
                return True
            if not (13<=local.hour<16):
                return False
            # During opening, ask a short question rather than treating an
            # unanchored conversational "я тут" as attendance.
            if self.store.record_update(update) and not q:
                oid=self.queue(f"attendance:clarify:{update}",chat,f"{self.name(sender)}, ты уже в клубе, на смене? Во сколько пришёл? Ответь «Да, в ЧЧ:ММ» или «Нет».",reply=message["message_id"])
                if oid:self.db.execute("INSERT OR REPLACE INTO r14_attendance_query(user_id,chat_id,day,prompt_id) VALUES(?,?,?,?)",(sender,chat,day,oid))
            return True
        if reply and not q:
            original=self.db.execute("SELECT event_key FROM outgoing WHERE target_chat_id=? AND sent_message_id=? ORDER BY id DESC LIMIT 1",(chat,reply)).fetchone()
            original_text=str((message.get("reply_to_message") or {}).get("text",""))[:300]
            if not ((original and str(original[0]).startswith(("r14:attendance:","opening-check:"))) or re.search(r"на смене|на месте|приш[её]л|в клубе",original_text,re.I)):
                return False
        if not re.fullmatch(r"(?:я\s+)?(?:уже\s+)?(?:тут|здесь)[.! ]*",value,re.I) or self.attendance(now).get(sender,("",""))[0]=="present":
            return False
        if self.store.record_update(update) and not q:
            oid=self.queue(f"attendance:clarify:{update}",chat,f"{self.name(sender)}, ты уже в клубе, на смене? Во сколько пришёл? Ответь «Да, в ЧЧ:ММ» или «Нет».",reply=message["message_id"])
            if oid: self.db.execute("INSERT OR REPLACE INTO r14_attendance_query(user_id,chat_id,day,prompt_id) VALUES(?,?,?,?)",(sender,chat,day,oid))
        return True

    def mark_attendance(self, sender, text, now=None):
        if not self.role(sender):
            return None
        if len(text)>300: return None
        text = clean(text, 300)
        if re.search(r"\b(?:не\s+(?:на|приш\w*|явил\w*|опозда\w*|опаздыва\w*|задерж\w*)|если|завтра|вчера)\b", text, re.I):
            return None
        now = now or datetime.now(timezone.utc)
        previous=self.attendance(now).get(sender,("",""))[0]
        parsed = language.parse(text)
        if LEAVE.match(text):
            status, eta = "left", ""
        elif ARRIVAL.fullmatch(text) or (parsed and parsed.personal and not parsed.clock):
            status, eta = "present", ""
        elif not re.search(r"\?", text):
            if previous in {"present", "left"}:
                return None
            eta_match=ETA.search(text)
            explicit=bool(re.search(r"\b(?:опаздываю|задерживаюсь|в пути|(?:еду|приеду|подъеду|буду)\s+(?:в клуб|на работу|на месте|на смене))\b",text,re.I))
            short_eta=bool(re.fullmatch(r"(?:(?:я\s+)?(?:буду|приеду|подъеду)\s+)?"+ETA.pattern,text.rstrip(".! "),re.I))
            if not language.late_statement(text) and not short_eta:
                return None
            if short_eta and re.fullmatch(ETA.pattern, text.rstrip(".! "), re.I) and not text.lower().startswith("через"):
                if previous != "late":
                    return None
            clock = LATE_CLOCK.search(text)
            if clock:
                h, m = map(int, clock.groups()[1:])
                local = now.astimezone(MSK)
                if h > 23 or m > 59 or (h,m) < (local.hour,local.minute):
                    return None
            # Bare ETA is a shift report only while opening or after an explicit late report.
            from .agent_workflows import enabled as local_intents_enabled
            normalized_eta=None
            if local_intents_enabled():
                explicit=explicit or bool(LATE_EXPLICIT.search(text))
                clocks=list(LATE_CLOCK.finditer(text))
                if explicit and len(clocks)==1:
                    h,m=map(int,clocks[0].groups()[1:])
                    if h<24 and m<60:normalized_eta=f"{clocks[0][1].casefold()} {h:02}:{m:02}"
                    else:eta_match=None
                if len(clocks)>1:eta_match=None
            if not explicit and not (short_eta and (previous=="late" or 13<=now.astimezone(MSK).hour<16)):
                return None
            status,eta="late",normalized_eta or (eta_match.group() if eta_match else "")
        else:
            return None
        self.db.execute("""INSERT INTO r14_attendance(day,user_id,status,eta,updated_at)
            VALUES(?,?,?,?,?) ON CONFLICT(day,user_id) DO UPDATE SET
            status=excluded.status,eta=excluded.eta,updated_at=excluded.updated_at""",
            (now.astimezone(MSK).date().isoformat(),sender,status,eta,now.isoformat()))
        return status, eta

    def recommend(self, summary, now=None):
        present = [u for u,(state,_) in self.attendance(now).items() if state == "present"]
        if len(present) == 1:
            return present[0]
        if len(present) != 2:
            return None
        low = summary.casefold()
        bar = bool(re.search(r"бар|кальян|посуд|напит|холодильник|кол[ау]|лед|лёд",low))
        admin = bool(re.search(r"турнир|дилер|фишк|стек|рассад|накладн|рейтинг|админ",low))
        if bar != admin:
            candidate=self.team().get("ilya" if bar else "artem")
            return candidate if candidate in present else None
        return None

    def resolve(self, text):
        name = text.strip().casefold().replace("ё","е")
        if name in {"артем","артема","артему","artem"}:
            return self.team().get("artem")
        if name in {"илья","илье","илью","ilya"}:
            return self.team().get("ilya")
        if compact():
            if name.isdecimal() and int(name) in self.team().values(): return int(name)
            matches=[u for u in self.team().values() if self.name(u).casefold().replace("ё","е")==name]
            if len(matches)==1:return matches[0]
        return None

    def shift_mode(self,n):
        row=self.db.execute("SELECT mode FROM r14_shift_mode WHERE item_id=?",(n,)).fetchone()
        return row[0] if row else ""

    def assign_shift(self,n,actor,mode):
        if mode not in {"auto","claim"}: raise ValueError("Invalid shift mode")
        self.assign(n,None,actor,False)
        self.db.execute("INSERT OR REPLACE INTO r14_shift_mode VALUES(?,?)",(n,mode))
        self.manager._history(n,"r14_shift_mode",actor,mode)

    def roster_buttons(self,n,proposal=False):
        buttons=[]
        for role,u in self.team().items():
            data=f"hj:task:{role if role in NAMES else 'u'+str(u)}:{n}" if proposal else f"r14:pick:{n}:{u:x}"
            buttons.append(_button(self.name(u),data))
        rows=[buttons[i:i+2] for i in range(0,len(buttons),2)]
        rows.append([_button("Кто на смене",f"hj:task:shift:{n}" if proposal else f"r14:shift:{n}"),
                     _button("Вся смена",f"hj:task:claimshift:{n}" if proposal else f"r14:claimshift:{n}")])
        return rows

    def eligible(self, item):
        return bool(item and ((item["source_type"] in {"operations","staff"} and
                              item["source_chat_id"] in task_groups(self.s)) or
                             item["source_type"] == "r14"))

    def meta(self, item_id):
        return self.db.execute("SELECT * FROM r14_tasks WHERE item_id=?", (item_id,)).fetchone()

    def owner_progress(self,row,kind,detail,identity):
        if not compact() or not row or not self.s.sending_enabled:return
        source,author=self.origin(row)
        if source not in task_groups(self.s) or author!=self.s.owner_user_id:return
        n=row["id"]
        token=hashlib.sha256(str(identity).encode()).hexdigest()[:24]
        text=(f"🔔 Задача #{n} — {kind}\n{clean(row['summary'],300)}\n"
              f"Исполнитель: {self.name(row['user_id'])}\n{clean(detail,500)}")
        event={"Исполнитель определён":"assigned","Исполнитель изменён":"reassigned",
               "Промежуточный результат":"milestone","Проблема решена":"resolved",
               "Задача закрыта":"closed","Возвращена на доработку":"returned",
               "Срок изменён":"due_changed","Перенос отклонён":"due_rejected"}
        code=event[kind]
        self.queue(f"owner-progress:{n}:{code}:{token}",author,text,
                   _markup([_button(f"Открыть #{n}",f"r14:open:{n}")]))
 
    def note(self,row,sender,text,update,explicit=False,*,chat=None):
        if chat is not None and getattr(self,'inventory',None):self.inventory.capture(row,sender,text,update,chat)
        value=clean(text,500)
        if not value:return
        n=row["id"]
        self.db.execute("INSERT OR REPLACE INTO r14_task_comments VALUES(?,?,?,?,?)",(n,row["revision"],value,sender,update))
        self.manager._history(n,"r14_progress" if explicit else "r14_comment",sender,value)
        # Only affirmative, clearly phrased milestones in exact task replies.
        # Ambiguous free text stays in history; no inferred completion.
        milestone=bool(re.search(r"\b(?:заказал[аи]?|отправил[аи]?|доставил[аи]?|доставлен[аоы]?|получил[аи]?|получен[аоы]?|согласовал[аи]?|согласован[аоы]?|подтвердил[аи]?|подтвержд[её]н[аоы]?|принят[аоы]?|заменил[аи]?|замен[её]н[аоы]?|вернул[аи]?|возвращ[её]н[аоы]?|устранил[аи]?|устран[её]н[аоы]?|готово|выполнен[аоы]?)\b",value,re.I))
        uncertain=bool(re.search(r"\?|\b(?:не|нет|если|возможно|наверное|планирую|завтра|попробую|нужно|надо|пока|будет|будут)\b",value,re.I))
        if explicit or (milestone and not uncertain):
            canonical=" ".join(value.casefold().split())
            self.owner_progress(row,"Промежуточный результат","Сообщение сотрудника: "+value,
                                f"{row['revision']}:{sender}:{canonical}")

    def assign(self, item_id, user_id, actor, personal=True):
        if personal: self.db.execute("DELETE FROM r14_shift_mode WHERE item_id=?",(item_id,))
        previous = self.meta(item_id)
        if previous and previous["user_id"] == user_id and bool(previous["personal"]) == bool(personal):
            return
        self.db.execute("""INSERT INTO r14_tasks(item_id,user_id,personal,assigned_by) VALUES(?,?,?,?)
            ON CONFLICT(item_id) DO UPDATE SET user_id=excluded.user_id,personal=excluded.personal,
            assigned_by=excluded.assigned_by,accepted_at=NULL,revision=r14_tasks.revision+1""",
            (item_id,user_id,int(personal),actor))
        self.db.execute("""INSERT INTO task_details(item_id,assignee) VALUES(?,?)
            ON CONFLICT(item_id) DO UPDATE SET assignee=excluded.assignee,updated_at=CURRENT_TIMESTAMP""",
            (item_id,self.name(user_id) if user_id else ""))
        self.manager._history(item_id,"r14_assignment",actor,self.name(user_id))
        row=self.task(item_id)
        if row and row["status"]=="approved" and user_id and previous and previous["user_id"]!=user_id:
            if not personal or actor!=self.s.owner_user_id:
                self.owner_progress(row,"Исполнитель определён" if not previous["user_id"] else "Исполнитель изменён",
                                    "Назначение по смене." if not personal else "Изменение ответственным руководителем.",row["revision"])

    def sync(self, now=None):
        for row in self.db.execute("""SELECT w.*,d.assignee FROM work_items w
            LEFT JOIN task_details d ON d.item_id=w.id WHERE w.status IN ('pending','approved')""").fetchall():
            if not self.eligible(row):
                continue
            source,author=self.origin(row)
            self.remember_origin(row["id"],source,author)
            meta = self.meta(row["id"])
            explicit = self.resolve(row["assignee"] or "")
            if meta is None:
                if row["assignee"] and not explicit:
                    self.db.execute("INSERT INTO r14_tasks(item_id,personal) VALUES(?,1)",(row["id"],))
                else:
                    chosen = explicit or (self.recommend(row["summary"],now) if row["status"]=="approved" else None)
                    self.assign(row["id"],chosen,self.s.owner_user_id,bool(explicit))
            elif explicit and meta["user_id"] != explicit:
                # The legacy, verified R1.3 STAFF approval can override a tentative name.
                audit=self.db.execute("SELECT actor_user_id FROM audit WHERE item_id=? AND event_type='item_approved' ORDER BY id DESC LIMIT 1",(row["id"],)).fetchone()
                actor=audit[0] if audit and audit[0] in managers(self.s) else self.s.owner_user_id
                self.assign(row["id"],explicit,actor,True)
            elif row["status"]=="approved" and meta["user_id"] is None and not meta["personal"]:
                mode=self.shift_mode(row["id"]) if compact() else ""
                if mode=="claim": continue
                chosen = self.recommend(row["summary"],now)
                if mode=="auto":
                    present=[u for u,(state,_) in self.attendance(now).items() if state=="present" and u in self.team().values()]
                    if present and not chosen:
                        day=(now or datetime.now(timezone.utc)).astimezone(MSK).date().isoformat()
                        chosen=next((x[0] for x in self.db.execute("SELECT user_id FROM r14_attendance WHERE day=? AND status='present' ORDER BY updated_at,user_id",(day,)) if x[0] in present),None)
                if chosen:
                    self.assign(row["id"],chosen,meta["assigned_by"] if meta["assigned_by"] in managers(self.s) else self.s.owner_user_id,False)
            elif not meta["personal"] and meta["user_id"]:
                # Never silently transfer an active task. Inform management when its shift changes.
                statuses = self.attendance(now)
                if statuses.get(meta["user_id"], ("",""))[0] == "left":
                    suggested = self.recommend(row["summary"],now)
                    if suggested and suggested != meta["user_id"]:
                        target=self.author(row)
                        if target is not None:
                            self.queue(f"private:handoff:{row['id']}:{meta['revision']}",target,
                                f"#{row['id']}: сотрудник закончил смену. Можно передать {self.name(suggested)} через /assign.")

    def task(self, item_id):
        return self.db.execute("""SELECT w.*,m.user_id,m.personal,m.assigned_by,m.accepted_at,m.issue,m.request_due,
            m.revision,d.assignee,d.due_at_utc,d.reported_at,d.report,d.reported_by
            FROM r14_tasks m JOIN work_items w ON w.id=m.item_id
            LEFT JOIN task_details d ON w.id=d.item_id WHERE w.id=?""",(item_id,)).fetchone()

    def task_rows(self, user=None, include_pending=False):
        states = ("pending","approved") if include_pending else ("approved",)
        query = """SELECT w.id FROM r14_tasks m JOIN work_items w ON w.id=m.item_id
            WHERE w.status IN (""" + ",".join("?" for _ in states) + ")"
        args = list(states)
        if user is not None:
            query += " AND m.user_id=?"
            args.append(user)
        query += " ORDER BY (w.priority='high') DESC,w.id DESC"
        return [self.task(r[0]) for r in self.db.execute(query,args)]

    def status(self, row):
        if row["status"] == "done": return "Принято руководством"
        if row["status"] == "rejected": return "Отклонено"
        if row["status"] == "pending": return "На согласовании"
        if row["reported_at"]: return "Отчёт на проверке"
        if row["issue"]: return "Есть проблема"
        if row["request_due"]: return "Запрошен перенос"
        if compact() and not row["user_id"] and self.shift_mode(row["id"]): return "Ожидает исполнителя смены"
        return "В работе" if row["accepted_at"] else "Назначено"

    def card(self,row,private=False):
        n = row["id"]
        label = self.mention(row["user_id"]) if row["user_id"] else (esc(row["assignee"]) + " (ID не подтверждён)" if row["assignee"] else "Не назначен")
        if compact() and not row["user_id"] and self.shift_mode(n):
            label="Кто на смене" if self.shift_mode(n)=="auto" else "Вся смена (взять в работу)"
        actor = ("владелец" if row["assigned_by"]==self.s.owner_user_id else
                 "руководитель" if row["assigned_by"] in managers(self.s) else "не указан")
        text = (f"<b>Задача #{n}</b> • {esc(self.status(row))}\n{esc(clean(row['summary'],350))}\n"
                f"Ответственный: {label}\nНазначил/согласовал: {actor}\n"
                f"Срок: {esc(_show_date(row['due_at_utc']))}\n"
                f"Приоритет: {'высокий' if row['priority']=='high' else 'обычный'}")
        from .group_workflows import amendments
        updates=amendments(self.db,n)
        if updates:
            total=sum(len(a["body"]) for a in updates)
            if total<=1800:
                text+="\nУточнения руководства (последние имеют приоритет при противоречии):"+"".join("\n"+str(i)+". "+esc(a["body"]) for i,a in enumerate(updates,1))
            else:
                text+=f"\nУточнения руководства: {len(updates)}. Полные тексты в отдельных сообщениях согласования и истории задачи; последнее: "+esc(updates[-1]["body"][:500])
        read=self.db.execute("SELECT status,outgoing_ids FROM group_workflows WHERE task_id=? ORDER BY update_id DESC LIMIT 1",(n,)).fetchone()
        if read:
            if read["status"]=="blocked":text+="\nСписок JACK: не подготовлен, требуется сверка."
            else:
                ids=json.loads(read["outgoing_ids"])
                delivered=bool(ids) and all(self.db.execute("SELECT 1 FROM outgoing WHERE id=? AND sent_message_id IS NOT NULL",(i,)).fetchone() for i in ids)
                text+="\nСписок JACK: "+("отправлен в исходный чат" if delivered else "подготовлен, доставка ещё не подтверждена")+"."
        if private or compact():
            if row["report"]: text += "\nОтчёт: "+esc(row["report"][:1000])
            if row["issue"]: text += "\nПроблема: "+esc(row["issue"][:350])
            if row["request_due"]: text += "\nЗапрос срока: "+esc(row["request_due"][:200])
        if compact():
            comment=self.db.execute("SELECT body FROM r14_task_comments WHERE item_id=? AND revision=?",(n,row["revision"])).fetchone()
            if comment: text+="\nКомментарий: "+esc(comment[0][:350])
        if compact() and not private:
            pending=self.db.execute("SELECT action FROM r14_card_inputs WHERE item_id=? AND revision=? AND created_at>=datetime('now','-30 minutes') ORDER BY created_at DESC LIMIT 1",(n,row["revision"])).fetchone()
            if pending:
                text+="\n↳ Ответь на эту карточку: "+{"issue":"причина проблемы","due":"новый срок (ISO, с часовым поясом)","report":"текст или фотоотчёт","progress":"существенный промежуточный результат"}[pending[0]]
        buttons=[]
        revision_suffix=f":{row['revision']}" if updates else ""
        if row["status"]=="pending":
            buttons.append([_button("✅ Утвердить",f"r14:approve:{n}"),_button("❌ Отклонить",f"r14:reject:{n}")])
        if row["status"]=="approved":
            if row["reported_at"]:
                buttons.append([_button("✅ Принять отчёт",f"r14:close:{n}:{row['revision']}"),_button("↩ На доработку",f"r14:return:{n}:{row['revision']}")])
            elif row["user_id"]:
                buttons.extend([[_button("Принял в работу",f"r14:accept:{n}{revision_suffix}"),_button("Выполнено",f"r14:report:{n}{revision_suffix}")],
                    [_button("Перенести срок",f"r14:due:{n}{revision_suffix}"),_button("Есть проблема",f"r14:issue:{n}{revision_suffix}")]])
        if compact() and row["status"]=="approved" and not row["user_id"] and self.shift_mode(n)=="claim":
            buttons.append([_button("Взять в работу",f"r14:take:{n}{revision_suffix}")])
        if row["status"] in {"pending","approved"} and not row["reported_at"]:
            if compact():
                if row["status"]=="approved" and row["user_id"]:
                    buttons.append([_button("Сообщить прогресс",f"r14:progress:{n}{revision_suffix}")])
                if row["issue"] and row["user_id"]:
                    buttons.append([_button("Проблема решена",f"r14:resolved:{n}{revision_suffix}")])
                if row["user_id"]: buttons.append([_button("Переназначить",f"r14:choose:{n}")])
                else: buttons.extend(self.roster_buttons(n))
            else: buttons.append([_button("Артёму",f"r14:artem:{n}"),_button("Илье",f"r14:ilya:{n}")])
        if (private or compact()) and row["status"]=="approved" and row["request_due"]:
            token=hashlib.sha256(row["request_due"].encode()).hexdigest()[:10]
            buttons.append([_button("Согласовать срок",f"r14:approve_due:{n}:{token}"),_button("Отклонить перенос",f"r14:reject_due:{n}:{token}")])
        return text,{"inline_keyboard":buttons}

    def board(self, rows, heading):
        return "<b>"+esc(heading)+"</b>\n"+("\n".join(
            f"#{r['id']} {esc(self.status(r))} · {esc(self.name(r['user_id']))} · "
            f"{esc(_show_date(r['due_at_utc']))}\n{esc(clean(r['summary'],100))}" for r in rows[:16])
            if rows else "Открытых задач нет.") + (f"\nВсего: {len(rows)}. /tasks" if len(rows)>16 else "")

    def adopt_proposal(self,n,chat,base_id):
        # The existing proposal becomes the one canonical group card.
        self.db.execute("""INSERT OR IGNORE INTO r14_render(kind,chat_id,item_id,version,signature,base_id)
            VALUES('card',?,?,0,'',?)""",(chat,n,base_id))
        row=self.task(n)
        if row:
            text,markup=self.card(row)
            self.render("card",chat,n,text,markup)

    def render(self,kind,chat,item,text,markup=None):
        signature=hashlib.sha256((text+json.dumps(markup,sort_keys=True,ensure_ascii=False)).encode()).hexdigest()
        row=self.db.execute("SELECT * FROM r14_render WHERE kind=? AND chat_id=? AND item_id=?",
                            (kind,chat,item)).fetchone()
        if row and row["signature"]==signature: return
        version=(row["version"]+1) if row else 1
        base=self.db.execute("SELECT * FROM outgoing WHERE id=?",(row["base_id"],)).fetchone() if row and row["base_id"] else None
        if base and base["sent_at"] is None:
            self.db.execute("UPDATE outgoing SET text=?,reply_markup_json=? WHERE id=?",
                (bounded_html(text),json.dumps(markup,ensure_ascii=False) if markup else None,base["id"]))
            base_id=base["id"]
        elif base and base["sent_message_id"]:
            base_id=base["id"]
            waiting=self.db.execute("SELECT id FROM outgoing WHERE event_key GLOB ? AND sent_at IS NULL ORDER BY id DESC LIMIT 1",(f"r14:edit:{kind}:{chat}:{item}:*",)).fetchone() if compact() else None
            if waiting:
                self.db.execute("UPDATE outgoing SET text=?,reply_markup_json=? WHERE id=?",(bounded_html(text),json.dumps(markup,ensure_ascii=False) if markup else None,waiting[0]))
            else: self.queue(f"edit:{kind}:{chat}:{item}:{version}",chat,text,markup,base["sent_message_id"],raw=True)
        else:
            base_id=self.queue(f"{kind}:{chat}:{item}:{version}",chat,text,markup,raw=True)
        self.db.execute("""INSERT INTO r14_render(kind,chat_id,item_id,version,signature,base_id)
            VALUES(?,?,?,?,?,?) ON CONFLICT(kind,chat_id,item_id) DO UPDATE SET
            version=excluded.version,signature=excluded.signature,base_id=excluded.base_id""",
            (kind,chat,item,version,signature,base_id))

    def visible(self,row,chat):
        return chat in task_groups(self.s) and self.origin(row)[0]==chat

    def refresh(self):
        if not self.s.sending_enabled: return
        active=self.task_rows()
        for chat in task_groups(self.s):
            visible=[r for r in active if self.visible(r,chat)]
            if visible or self.db.execute("SELECT 1 FROM r14_render WHERE kind='board' AND chat_id=? AND item_id=0",(chat,)).fetchone():
                self.render("board",chat,0,self.board(visible,"📋 Задачи команды"))
            ids={r["id"] for r in visible}
            ids.update(r[0] for r in self.db.execute("SELECT item_id FROM r14_render WHERE kind='card' AND chat_id=?",(chat,)))
            for n in sorted(ids):
                row=self.task(n)
                if row and row["status"]!="pending" and self.visible(row,chat):
                    text,markup=self.card(row)
                    self.render("card",chat,n,text,markup)
                elif row and not self.visible(row,chat):
                    # Only edit an existing mirrored card. Never post a new
                    # notice in an unrelated chat or keep stale action buttons.
                    previous=self.db.execute("SELECT r.base_id,o.sent_message_id FROM r14_render r JOIN outgoing o ON o.id=r.base_id WHERE r.kind='card' AND r.chat_id=? AND r.item_id=?",(chat,n)).fetchone()
                    if previous and previous["sent_message_id"]:
                        self.render("card",chat,n,RETIRED_CARD,None)

    def list_private(self,user,update):
        rows=self.task_rows(None if user in managers(self.s) else user, False)
        if compact() and user not in managers(self.s) and self.attendance().get(user,("",""))[0]=="present":
            rows+= [r for r in self.task_rows() if not r["user_id"] and self.shift_mode(r["id"])=="claim"]
        text=self.board(rows,"Мои задачи" if user not in managers(self.s) else "Утверждённые задачи")
        if user in managers(self.s):
            count=len(self.task_rows(None,True))-len(rows)
            if count: text+=f"\nПредложения: {count} — /task_proposals"
        self.queue(f"personal:{update}",user,text,
            {"inline_keyboard":[[_button(f"Открыть #{r['id']}",f"r14:open:{r['id']}")] for r in rows[:16]]},raw=True)

    def report(self,row,sender,text,photo,update,chat):
        if getattr(self,'inventory',None):self.inventory.capture(row,sender,text,update,chat)
        text=clean(text,1000)
        if not text and not photo: return False
        n=row["id"]
        self.db.execute("""INSERT INTO task_details(item_id,reported_at,report,reported_by)
            VALUES(?,CURRENT_TIMESTAMP,?,?) ON CONFLICT(item_id) DO UPDATE SET
            reported_at=CURRENT_TIMESTAMP,report=excluded.report,reported_by=excluded.reported_by,
            updated_at=CURRENT_TIMESTAMP""",(n,text or "Фотоотчёт",sender))
        self.db.execute("UPDATE r14_tasks SET issue='',request_due='',revision=revision+1 WHERE item_id=?",(n,))
        self.manager._history(n,"r14_report",sender,text or "Фотоотчёт")
        if photo:
            self.db.execute("INSERT OR REPLACE INTO r14_proofs VALUES(?,?,?)",(n,photo,sender))
        else:
            self.db.execute("DELETE FROM r14_proofs WHERE item_id=?",(n,))
        updated=self.task(n)
        card,markup=self.card(updated,True)
        source,_=self.origin(updated)
        target=self.author(updated)
        destinations=[]
        # If submitted inside the source chat, that report is already there.
        # Otherwise publish the report back only to the original group.
        if source in task_groups(self.s) and chat!=source:
            if not compact(): self.queue(f"origin_report:{n}:{update}:{source}",source,card,markup,raw=True)
            destinations.append(source)
        if target is not None and target!=sender:
            self.queue(f"review:{n}:{update}:{target}",target,card,markup if target in managers(self.s) else None,raw=True)
            destinations.append(target)
        if photo:
            for dest in dict.fromkeys(destinations):
                oid=self.queue(f"proof:{n}:{update}:{dest}",dest,f"Фотоотчёт по задаче #{n}")
                if oid: self.db.execute("INSERT OR IGNORE INTO r14_photo_outbox VALUES(?,?)",(oid,photo))
        return True

    def request(self,row,sender,action,text,photo,update,chat):
        if row["status"]!="approved" or row["reported_at"] or row["user_id"]!=sender: return
        if chat!=sender and not self.visible(row,chat): return
        if action=="report":
            ok=self.report(row,sender,text,photo,update,chat)
            if ok and not compact(): self.queue(f"prompt:ack:{update}",chat,"Отчёт сохранён. Статус задачи обновится в исходном чате.")
            return
        value=clean(text,500)
        if not value: return
        if action=="progress" and compact():
            self.note(row,sender,text,update,explicit=True,chat=chat)
            return
        if action=="due":
            parsed=as_utc(value)
            if not parsed:
                oid=self.queue(f"prompt:ack:{update}",chat,"Укажи новый срок в формате 2026-12-03T18:00+03:00 (будущая дата); ответь на это сообщение.")
                if oid:
                    self.db.execute("INSERT OR REPLACE INTO r14_inputs(user_id,chat_id,item_id,action,prompt_id) VALUES(?,?,?,?,?)",(sender,chat,row["id"],"due",oid))
                return
            if compact() and row["request_due"]==parsed: return
            self.db.execute("UPDATE r14_tasks SET request_due=? WHERE item_id=?",(parsed,row["id"]))
        else:
            if compact() and row["issue"]==value: return
            self.db.execute("UPDATE r14_tasks SET issue=? WHERE item_id=?",(value,row["id"]))
        self.manager._history(row["id"],"r14_"+action,sender,value)
        updated=self.task(row["id"])
        card,markup=self.card(updated,True)
        source,_=self.origin(updated)
        target=self.author(updated)
        if not compact() and source in task_groups(self.s) and source!=chat:
            self.queue(f"origin_report:{row['id']}:{update}:{source}",source,card,markup,raw=True)
        if target is not None and target!=sender:
            self.queue(f"review:{row['id']}:{update}:{target}",target,card,markup if target in managers(self.s) else None,raw=True)
        if not compact(): self.queue(f"prompt:ack:{update}",chat,"Запрос сохранён в карточке задачи.")

    def newtask(self,actor,update,text,*,approved_by_owner=False):
        # A manager explicitly specifies a person or the shift, not a model guess.
        if approved_by_owner and actor!=self.s.owner_user_id:
            raise ValueError('owner approval required')
        role,sep,summary=text.partition("|")
        summary=clean(summary,350)
        if not sep or len(summary)<3 or (not self.resolve(role) and role.strip().casefold()!="смена"):
            return "Формат: /newtask Артём | текст; или /newtask смена | текст"
        user=self.resolve(role)
        # Private manager message uses its original update id, never a synthetic source from iiko.
        finding=Finding(True,summary,"operations","normal",assignee=self.name(user) if user else "")
        n=self.store.create_item(update_id=update,chat_id=actor,message_id=0,
                                 source_type="r14",text=summary,finding=finding)
        self.remember_origin(n,actor,actor)
        self.manager.capture(n,finding,summary)
        if compact() and not user: self.assign_shift(n,actor,"auto")
        else: self.assign(n,user,actor,bool(user))
        if approved_by_owner:
            self.store.review(n,"pending","approved",actor)
        card,markup=self.card(self.task(n),True)
        self.queue(f"personal:new:{update}",actor,card,markup,raw=True)
        if approved_by_owner:self.refresh()
        return None

    def train(self,update,text):
        action="set"
        key=""
        if text.startswith("/knowledge_edit "):
            key,_,value=text[len("/knowledge_edit "):].partition(" ")
        elif text.startswith("/knowledge_delete "):
            key=text[len("/knowledge_delete "):].strip()
            value="";action="delete"
        else:
            value=re.sub(r"^(?:/train|(?:джек[, ]+)?запомни(?:,? что)?|правило:)\s*","",text,flags=re.I)
            key="r14_"+hashlib.sha256(value.encode()).hexdigest()[:12]
        value=clean(value,1500)
        if not KEY.fullmatch(key) or (action=="set" and not 10<=len(value)<=1500) or "[скрыт секрет]" in value:
            return "Нужно правило от 10 до 1500 символов, без паролей и токенов."
        n=self.db.execute("INSERT INTO r14_training(key,value,action) VALUES(?,?,?)",(key,value,action)).lastrowid
        self.queue(f"personal:train:{update}",self.s.owner_user_id,
            f"Подтверди изменение общей памяти клуба:\n{key}: {value if action=='set' else 'удалить правило'}\nПосле подтверждения правило будет доступно в рабочих обсуждениях.",
            _markup([_button("Запомнить / применить",f"r14:train_yes:{n}"),_button("Отмена",f"r14:train_no:{n}")]))
        return None

    def repeat(self,actor,text):
        # Repeat rules are approved templates. No historical catch-up.
        left,sep,summary=text.partition("|")
        parts=left.split()
        if not sep or len(parts)!=3 or parts[0] not in {"daily","weekly"}:
            return "Формат: /repeat daily 17:00 Артём | текст (weekly — еженедельно)."
        try:
            clock=datetime.strptime(parts[1],"%H:%M").strftime("%H:%M")
        except ValueError:
            return "Время в формате ЧЧ:ММ."
        role=self.role(self.resolve(parts[2])) or ("shift" if parts[2].casefold()=="смена" else "")
        summary=clean(summary,350)
        if not role or len(summary)<3: return "Укажи Артёма, Илью или смена и текст."
        n=self.db.execute("INSERT INTO r14_repeat(cadence,clock,role,summary,creator,start_day) VALUES(?,?,?,?,?,?)",
            (parts[0],clock,role,summary,actor,datetime.now(MSK).date().isoformat())).lastrowid
        return f"Повтор #{n} сохранён. /repeats, /repeat_stop {n}"

    def manager_command(self,actor,update,text,allow_dialogue=True):
        parts=text.strip().split(maxsplit=2)
        if not parts: return False
        natural=re.sub(r"^джек[,! ]+","",text.strip(),flags=re.I)
        if re.fullmatch(r"(?:покажи|какие у нас) (?:все )?задачи[?!. ]*",natural,re.I):
            text="/r14_tasks";parts=text.split()
        elif re.fullmatch(r"кто (?:сегодня )?на смене[?!. ]*",natural,re.I):
            text="/onshift";parts=text.split()
        elif (m:=re.fullmatch(r"назначь задачу\s+#?(\d+)\s+(арт[её]му|илье)[.! ]*",natural,re.I)):
            text=f"/assign {m[1]} {m[2]}";parts=text.split(maxsplit=2)
        cmd=parts[0].lower()
        tail=text.strip().partition(" ")[2]
        answer=None
        if cmd=="/team_setup" and actor==self.s.owner_user_id:
            # Bootstrap response uses legacy private outbox until the feature is active.
            answer=self.setup(text)
            if self.s.sending_enabled:
                self.store.queue(f"r14-setup:{update}",actor,answer)
            return True
        if not self.active(): return False
        if cmd in {"/r14_tasks","/mytasks"} or (actor!=self.s.owner_user_id and cmd in {"/start","/tasks","/board"}):
            self.list_private(actor,update);return True
        if cmd=="/task_proposals":
            if actor==self.s.owner_user_id: return False
            if actor not in managers(self.s): return False
            rows=[r for r in self.task_rows(None,True) if r["status"]=="pending"]
            self.queue(f"personal:{update}",actor,self.board(rows,"Предложения на проверку (не поручения)"),
                {"inline_keyboard":[[_button(f"Открыть #{r['id']}",f"r14:open:{r['id']}")] for r in rows[:16]]},raw=True)
            return True
        if cmd=="/team_list" and actor in managers(self.s) and compact():
            answer="Сотрудники:\n"+"\n".join(f"{self.name(u)} — {u}" for u in self.team().values())
        elif cmd=="/team_add" and actor==self.s.owner_user_id and compact():
            args=tail.split(maxsplit=1)
            if len(args)!=2 or not args[0].isdecimal() or not 0<int(args[0])<2**53 or int(args[0]) in managers(self.s) or int(args[0]) in self.team().values() or len(self.team())>=12:
                answer="Формат: /team_add TELEGRAM_ID Имя. Только новый сотрудник, максимум 12."
            elif not re.fullmatch(r"[А-Яа-яЁёA-Za-z][А-Яа-яЁёA-Za-z -]{1,39}",args[1].strip()) or self.resolve(args[1]):
                answer="Укажи уникальное имя сотрудника."
            else:
                uid=int(args[0]);self.db.execute("INSERT INTO r14_team VALUES(?,?)",("u"+str(uid),uid))
                self.db.execute("INSERT INTO r14_team_names VALUES(?,?)",(uid,args[1].strip()))
                answer=f"Сотрудник {self.name(uid)} добавлен. Для личных задач нужно открыть бота и нажать /start."
        elif cmd=="/onshift": answer=self.shift_text(include_sources=actor==self.s.owner_user_id)
        elif cmd=="/newtask" or re.match(r"^(?:джек[, ]+)?поставь задачу\s",text,re.I):
            if cmd=="/newtask":
                brief=tail
            else:
                spoken=re.sub(r"^(?:джек[, ]+)?поставь задачу\s+","",text,flags=re.I)
                m=re.match(r"^(арт[её]му|илье|смене|смена|на смену)\s*[:—-]?\s+(.+)$",spoken,re.I)
                brief=(("смена" if m[1].casefold() in {"смене","смена","на смену"} else m[1])+" | "+m[2]) if m else spoken.replace(":"," | ",1)
            answer=self.newtask(actor,update,brief)
        elif cmd=="/repeat": answer=self.repeat(actor,tail)
        elif cmd=="/repeats":
            answer="Повторяющиеся задачи:\n"+"\n".join(f"#{r['id']} {r['cadence']} {r['clock']} {r['summary']}" for r in self.db.execute("SELECT * FROM r14_repeat WHERE active=1"))
        elif cmd=="/repeat_stop":
            if tail.isdecimal():
                self.db.execute("UPDATE r14_repeat SET active=0 WHERE id=?",(int(tail),))
                answer="Повтор отключён."
            else: answer="Формат: /repeat_stop ID"
        elif cmd in {"/assign","/due","/approve","/reject","/done","/history"}:
            if len(parts)<2 or not parts[1].isdigit(): return False
            n=int(parts[1]);item=self.store.get_item(n)
            if not self.eligible(item): return False
            if cmd=="/assign":
                user=self.resolve(parts[2]) if len(parts)==3 else None
                current=self.task(n)
                if compact() and len(parts)==3 and parts[2].casefold() in {"смена","вся смена"} and item["status"] in {"pending","approved"} and not (current and current["reported_at"]):
                    self.assign_shift(n,actor,"claim" if parts[2].casefold()=="вся смена" else "auto");answer="Назначение на смену сохранено."
                elif user and item["status"] in {"pending","approved"} and not (current and current["reported_at"]):
                    self.assign(n,user,actor);answer=f"Задача #{n}: {self.name(user)}."
                else: answer="Укажи открытый пункт и Артёма или Илью."
            elif cmd=="/due":
                due=as_utc(parts[2]) if len(parts)==3 else None
                if due and item["status"] in {"pending","approved"}:
                    old_due=self.db.execute("SELECT due_at_utc FROM task_details WHERE item_id=?",(n,)).fetchone()
                    self.db.execute("""INSERT INTO task_details(item_id,due_at_utc) VALUES(?,?)
                        ON CONFLICT(item_id) DO UPDATE SET due_at_utc=excluded.due_at_utc""",(n,due))
                    self.db.execute("UPDATE r14_tasks SET request_due='' WHERE item_id=?",(n,))
                    self.manager._history(n,"r14_due",actor,due);answer="Срок сохранён."
                    if actor!=self.s.owner_user_id and (not old_due or old_due[0]!=due):
                        self.owner_progress(self.task(n),"Срок изменён",_show_date(due),update)
                else: answer="Укажи будущий срок ISO с часовым поясом."
            elif cmd=="/history":
                answer=self.manager.owner_command(cmd,parts,update)
            else:
                before,after=("approved","done") if cmd=="/done" else ("pending","approved" if cmd=="/approve" else "rejected")
                changed=self.store.review(n,before,after,actor)
                if changed and after=="done" and actor!=self.s.owner_user_id:
                    self.owner_progress(self.task(n),"Задача закрыта","Закрыта руководителем.",update)
                answer="Статус изменён." if changed else "Недопустимый статус."
        elif actor==self.s.owner_user_id and (cmd in {"/train","/knowledge_edit","/knowledge_delete"} or re.match(r"^(?:джек[, ]+)?(?:запомни\b|правило:)",text,re.I)):
            answer=self.train(update,text)
        elif actor==self.s.owner_user_id and cmd=="/knowledge_find":
            terms=clean(tail,200).casefold().split()
            rows=[r for r in self.db.execute("SELECT key,value FROM knowledge ORDER BY key") if terms and all(t in (r["key"]+" "+r["value"]).casefold() for t in terms)]
            answer="\n".join(f"{r['key']}: {r['value'][:300]}" for r in rows[:10]) or "Совпадений нет."
        elif allow_dialogue and not text.startswith("/") and text not in {"📋 Задачи","📊 Сводка"}:
            answer=self.private_dialogue(actor,text)
        else: return False
        if answer is not None: self.queue(f"personal:{update}",actor,answer)
        return True

    def private_dialogue(self,actor,text):
        safe=clean(text,1200)
        model=getattr(self.analyzer,"dialogue_turn",None)
        if not callable(model): return "Диалоговая модель недоступна. /newtask, /r14_tasks, /onshift."
        count=self.db.execute("SELECT COUNT(*) FROM r14_dialogue WHERE user_id=? AND created_at>=datetime('now','-1 hour')",(actor,)).fetchone()[0]
        if count>=30: return "Лимит личного диалога на час исчерпан."
        history=self.db.execute("SELECT question,answer FROM r14_dialogue WHERE user_id=? ORDER BY id DESC LIMIT 8",(actor,)).fetchall()
        context="\n".join(f"Вопрос: {r['question']}\nОтвет: {r['answer']}" for r in reversed(history))[-2800:]
        context+= "\nФактические задачи:\n"+self.board(self.task_rows(),"Задачи")[:1100]
        setter=getattr(self.analyzer,"set_context",None)
        if callable(setter): setter(self.manager.knowledge_context())
        try:
            data=model(role="owner",topic="личный рабочий диалог",message=safe,context=context,direct=True)
            reply=clean(data.get("reply",""),1200) if isinstance(data,dict) else ""
        except Exception:
            log.warning("R1.4 private dialogue unavailable")
            reply=""
        reply=reply or "Не удалось сформировать ответ. Ничего не изменено."
        self.db.execute("INSERT INTO r14_dialogue(user_id,question,answer) VALUES(?,?,?)",(actor,safe,reply))
        return reply

    def ask_unclear_shift(self, update, message, chat, sender, text):
        """Run after local handlers and outside the SQLite write transaction."""
        from .task_admission import explicit_action, incident_signal, DIRECT_BOT
        from .agent_workflows import enabled as local_intents_enabled
        classify = getattr(self.analyzer,"shift_hint",None)
        if not (callable(classify) and compact() and local_intents_enabled()
                and self.s.sending_enabled and self.s.dialogue_enabled
                and chat in self.s.dialogue_chat_ids and chat in self.s.task_suggestion_chat_ids
                and os.getenv("HJOPS_API_BUDGET_ENABLED")=="true"
                and language.trusted(message) and not message.get("reply_to_message")
                and language.maybe_arrival(text) and not DIRECT_BOT.search(text)
                and not explicit_action(text) and not incident_signal(text)
                and self.active() and self.role(sender)):
            return False
        now = datetime.now(MSK)
        day = now.date().isoformat()
        if not 13 <= now.hour < 16:
            return False
        stamp = message.get("date")
        if stamp is not None and (type(stamp) is not int or not 0 <= now.timestamp()-stamp <= 1800):
            return False

        def eligible():
            return (self.attendance(now).get(sender,("",))[0] not in {"present","left"}
                    and not self.db.execute("SELECT 1 FROM processed_updates WHERE update_id=?", (update,)).fetchone()
                    and not self.db.execute("""SELECT 1 FROM r14_attendance_query WHERE user_id=? AND chat_id=?
                        AND day=? AND created_at>=datetime('now','-30 minutes')""",(sender,chat,day)).fetchone())
        if not eligible():
            return False
        try:
            hint = classify(text)
        except Exception as exc:
            log.warning("Shift hint unavailable: %s",type(exc).__name__)
            return False
        if hint != "ask_arrival":
            return False
        with self.db:
            if not eligible() or not self.store.record_update(update):
                return False
            prompt = self.queue(f"attendance:clarify:{update}",chat,
                                f"{self.name(sender)}, ты уже на смене? Во сколько пришёл?",
                                reply=message["message_id"])
            if prompt:
                self.db.execute("""INSERT OR REPLACE INTO r14_attendance_query(user_id,chat_id,day,prompt_id)
                    VALUES(?,?,?,?)""",(sender,chat,day,prompt))
        return True

    def _shift_message(self, update, message, chat, sender, text, employee):
        """One transaction with the update receipt. Named reports never change another account."""
        from .agent_workflows import enabled as local_intents_enabled
        if not language.trusted(message) or len(text)>300 or text.startswith("/"):
            return False
        if self.db.execute("SELECT 1 FROM processed_updates WHERE update_id=?", (update,)).fetchone():
            return True
        now = datetime.now(timezone.utc)
        local = now.astimezone(MSK)
        stamp = message.get("date")
        if stamp is not None and type(stamp) is not int:
            return False
        if type(stamp) is int:
            try:
                local = datetime.fromtimestamp(stamp, MSK)
            except (OverflowError, OSError, ValueError):
                return False
            if local.date() != now.astimezone(MSK).date() or local>now+timedelta(seconds=30):
                return False
        if self.db.execute("""SELECT 1 FROM r14_shift_sources
                WHERE day=? AND chat_id=? AND message_id=?""",
                (local.date().isoformat(),chat,message["message_id"])).fetchone():
            self.store.record_update(update)
            return True
        report = language.parse(text, [self.name(u) for u in self.team().values()])
        if report and report.others and report.clock:
            h, m = map(int, report.clock.split(":"))
            if h>23 or m>59 or (h,m)>(local.hour,local.minute):
                if self.store.record_update(update) and employee and report.personal:
                    self.queue(f"attendance:invalid:{update}",chat,"Укажи фактическое время прибытия сегодня.",reply=message["message_id"])
                return True
        if report and report.others:
            for person in report.others:
                self._source(message, chat, sender, "peer_report" if employee else "manager_report",
                             person, report.state, report.when, local)
            if not (report.personal and employee):
                self.store.record_update(update)
                return True
        if not employee:
            return False
        if self.attendance(now).get(sender, ("",))[0]=="left":
            return False
        if report and report.personal and report.clock:
            return self._confirm_clock(update,message,chat,sender,report,local)
        if self.clarify_attendance(update,message,chat,sender,text,local):
            return True
        if message.get("reply_to_message"):
            # Do not reinterpret a rejected short reply as a standalone confirmation.
            from .agent_intents import short_arrival
            if short_arrival(text):
                return False
        result = self.mark_attendance(sender,"На смене" if report and report.personal else text,now)
        if result is None:
            return False
        if self.store.record_update(update):
            state,eta=result
            self._source(message,chat,sender,"self",self.name(sender),state,eta,local)
            self.db.execute("DELETE FROM r14_attendance_query WHERE user_id=?",(sender,))
            if state=="late" and not eta:
                self.queue(f"attendance:eta:{update}",chat,f"{self.name(sender)}, через сколько будешь?",reply=message["message_id"])
            elif local_intents_enabled():
                answer=(f"{self.name(sender)}, опоздание зафиксировал: {eta}. По прибытии сообщи фактическое время." if state=="late" else
                        f"{self.name(sender)}, явку подтвердил со слов сотрудника." if state=="present" else
                        f"{self.name(sender)}, сообщение об окончании смены зафиксировал.")
                self.queue(f"attendance:recorded:{update}",chat,answer,reply=message["message_id"])
                self.sync(now)
        return True

    def handle(self,update,message,role,chat,sender,text):
        """Return True only for authenticated R1.4 traffic; legacy routing is unchanged otherwise."""
        if not self.active(): return False
        private=message.get("chat",{}).get("type")=="private" and chat==sender
        ismanager=sender in managers(self.s)
        employee=bool(self.role(sender))
        if not (ismanager or employee):
            if chat in task_groups(self.s) and re.fullmatch(r"/(?:tasks|board)(?:@\w+)?",text.strip(),re.I):
                if self.store.record_update(update):
                    self.queue(f"group:{update}",chat,self.board([r for r in self.task_rows() if self.visible(r,chat)],"Задачи команды"),raw=True)
                return True
            return bool(chat in task_groups(self.s) and re.match(r"^/report(?:@\w+)?(?:\s|$)",text.strip(),re.I))
        photo=message.get("photo")
        file_id=""
        if isinstance(photo,list) and photo and isinstance(photo[-1],dict):
            value=photo[-1].get("file_id")
            if isinstance(value,str) and 1<=len(value)<=512: file_id=value
        if private and sender!=self.s.owner_user_id:
            if not ready(self.db,sender) and text.strip()!="/start": return True
            if text.strip()=="/start":
                if self.store.record_update(update):
                    self.db.execute("INSERT OR IGNORE INTO r14_private VALUES(?)",(sender,))
                    self.list_private(sender,update)
                return True
        elif private:
            return False  # Existing owner composer and iiko commands take precedence.
        elif chat not in task_groups(self.s):
            return False
        elif not employee and not ismanager: return False
        from .agent_workflows import enabled as local_intents_enabled
        if local_intents_enabled() and not private and employee and DIRECT_RUDENESS.fullmatch(text.strip()):
            # Only direct speech to JACK, not swearing about a situation,
            # quoted material or an ordinary complaint to a colleague.
            mid=(message.get("reply_to_message") or {}).get("message_id")
            anchored=bool(type(mid) is int and self.db.execute("SELECT 1 FROM outgoing WHERE target_chat_id=? AND sent_message_id=?",(chat,mid)).fetchone())
            named=bool(re.match(r"^джек[, !:]",text.strip(),re.I))
            untrusted=any(message.get(k) for k in ("forward_origin","forward_date","forward_from","forward_from_chat","is_automatic_forward","via_bot","sender_chat")) or (message.get("from") or {}).get("is_bot")
            if not untrusted and (anchored or named):
                if self.store.record_update(update):
                    state,eta=self.attendance().get(sender,("",""))
                    attendance_reply=bool(anchored and self.db.execute("SELECT 1 FROM outgoing WHERE target_chat_id=? AND sent_message_id=? AND event_key LIKE 'r14:attendance:%'",(chat,mid)).fetchone())
                    fact=f" Время, которое ты сообщил, уже зафиксировано: {eta}. По прибытии подтверди явку." if attendance_reply and state=="late" and eta else ""
                    self.queue(f"attendance:conduct:{update}",chat,f"{self.name(sender)}, давай без грубости. Рабочие вопросы обсуждаем уважительно."+fact,reply=message["message_id"])
                return True
        pending=self.db.execute("""SELECT i.*,o.sent_message_id FROM r14_inputs i JOIN outgoing o ON o.id=i.prompt_id
            WHERE i.user_id=? AND i.chat_id=? AND i.created_at>=datetime('now','-30 minutes')""",(sender,chat)).fetchone()
        reply=message.get("reply_to_message") or {}
        if compact() and not private and reply.get("message_id") and not text.startswith("/"):
            entry=self.db.execute("""SELECT * FROM r14_card_inputs WHERE user_id=? AND chat_id=? AND anchor=? AND created_at>=datetime('now','-30 minutes')""",(sender,chat,reply["message_id"])).fetchone()
            if entry:
                if self.store.record_update(update):
                    self.db.execute("DELETE FROM r14_card_inputs WHERE user_id=? AND chat_id=? AND item_id=?",(sender,chat,entry["item_id"]))
                    row=self.task(entry["item_id"])
                    if row and row["revision"]==entry["revision"]: self.request(row,sender,entry["action"],text,file_id,update,chat)
                    self.refresh()
                return True
        if compact() and not private and reply.get("message_id") and not text.startswith("/") and text.strip():
            # A normal reply to the task's own card or original instruction is a note,
            # never an inferred completion or problem. Require one exact open task.
            mid=reply["message_id"]
            found=[]
            for row in self.task_rows(sender):
                if row["reported_at"] or not self.visible(row,chat): continue
                anchor=self.db.execute("SELECT o.sent_message_id FROM r14_render r JOIN outgoing o ON o.id=r.base_id WHERE r.kind='card' AND r.chat_id=? AND r.item_id=?",(chat,row["id"])).fetchone()
                if row["source_message_id"]==mid or (anchor and anchor[0]==mid): found.append(row)
            if len(found)==1 and not (pending and pending["sent_message_id"]==mid):
                if self.store.record_update(update):
                    row=found[0]
                    self.note(row,sender,text,update,chat=chat)
                    self.refresh()
                return True
        if pending and (private or (pending["sent_message_id"] and reply.get("message_id")==pending["sent_message_id"])) and not text.startswith("/"):
            if self.store.record_update(update):
                self.db.execute("DELETE FROM r14_inputs WHERE user_id=? AND chat_id=?",(sender,chat))
                row=self.task(pending["item_id"])
                if row: self.request(row,sender,pending["action"],text,file_id,update,chat)
            return True
        if not private and chat in self.s.task_suggestion_chat_ids and text.strip():
            if self._shift_message(update,message,chat,sender,text,employee):
                return True
        parts=text.strip().split(maxsplit=2)
        cmd=parts[0].split("@",1)[0].lower() if parts else ""
        if cmd=="/report":
            if self.store.record_update(update):
                row=self.task(int(parts[1])) if len(parts)>1 and parts[1].isdigit() else None
                if row and row["user_id"]==sender and (private or self.visible(row,chat)):
                    self.request(row,sender,"report",parts[2] if len(parts)==3 else "",file_id,update,chat)
                else: self.queue(f"prompt:denied:{update}",chat,"Отчёт может отправить назначенный исполнитель в исходном чате или в личке с JACK.")
            return True
        if cmd in {"/tasks","/mytasks","/r14_tasks","/board","/onshift"}:
            if self.store.record_update(update):
                if cmd=="/onshift": self.queue(f"group:{update}" if not private else f"personal:{update}",chat,self.shift_text())
                elif private: self.list_private(sender,update)
                else: self.queue(f"group:{update}",chat,self.board([r for r in self.task_rows() if self.visible(r,chat)],"Задачи команды"),raw=True)
            return True
        if private and ismanager:
            if self.store.record_update(update):
                if not self.manager_command(sender,update,text):
                    self.queue(f"personal:{update}",sender,"/r14_tasks, /newtask, /onshift, /assign, /due, /history")
            return True
        if private:
            if self.store.record_update(update):
                self.queue(f"personal:{update}",sender,"Открой /tasks и выбери карточку. Для отчёта ответь на запрос бота.")
            return True
        return False

    def anchor(self,callback,data):
        msg=callback.get("message") or {}
        chat=msg.get("chat") or {}
        cid=chat.get("id")
        if type(cid) is not int or type(msg.get("message_id")) is not int: return False
        row=self.db.execute("""SELECT reply_markup_json FROM outgoing WHERE target_chat_id=? AND sent_message_id=?
            AND event_key LIKE 'r14:%' ORDER BY id DESC LIMIT 1""",(cid,msg["message_id"])).fetchone()
        if not row or not row[0]: return False
        try:
            return any(b.get("callback_data")==data for line in json.loads(row[0]).get("inline_keyboard",[]) for b in line)
        except (ValueError,TypeError,AttributeError): return False

    def callback(self,update,callback):
        data=callback.get("data")
        if not isinstance(data,str) or not data.startswith("r14:"): return False
        match=re.fullmatch(r"r14:([a-z_]+):([1-9][0-9]{0,8})(?::([0-9a-f]{1,14}))?",data)
        src=callback.get("from") or {}
        chat=(callback.get("message") or {}).get("chat") or {}
        actor=src.get("id");cid=chat.get("id")
        if (not self.active() or not match or src.get("is_bot") or type(actor) is not int
            or not (actor in managers(self.s) or self.role(actor)) or not self.s.sending_enabled):
            return True
        private=chat.get("type")=="private" and cid==actor
        if not ((private and (actor==self.s.owner_user_id or ready(self.db,actor))) or
                (chat.get("type") in {"group","supergroup"} and cid in task_groups(self.s))):
            return True
        if not self.anchor(callback,data) or not self.store.record_update(update): return True
        action,n=match.group(1),int(match.group(2))
        if action in {"train_yes","train_no"}:
            if not private or actor!=self.s.owner_user_id: return True
            row=self.db.execute("SELECT * FROM r14_training WHERE id=? AND status='pending'",(n,)).fetchone()
            if row:
                if action=="train_yes":
                    if row["action"]=="delete": self.db.execute("DELETE FROM knowledge WHERE key=?",(row["key"],))
                    else: self.db.execute("""INSERT INTO knowledge(key,value,approved_by) VALUES(?,?,?)
                        ON CONFLICT(key) DO UPDATE SET value=excluded.value,approved_by=excluded.approved_by,updated_at=CURRENT_TIMESTAMP""",(row["key"],row["value"],actor))
                self.db.execute("UPDATE r14_training SET status=? WHERE id=?",("approved" if action=="train_yes" else "rejected",n))
                self.queue(f"personal:train:{update}",actor,"Память изменена." if action=="train_yes" else "Отменено.")
            return True
        row=self.task(n)
        if row is None or (not private and not self.visible(row,cid)): return True
        from .group_workflows import amendments
        if action in {"accept","report","due","issue","take","progress","resolved"} and amendments(self.db,n) and match.group(3)!=str(row["revision"]):
            self.queue(f"group:stale-action:{update}" if not private else f"personal:stale-action:{update}",cid,f"Задача #{n} уточнена. Открой актуальную карточку; прежнее действие не принято.")
            return True
        if action in {"close","return"} and match.group(3)!=str(row["revision"]):
            return True
        if action in {"approve_due","reject_due"} and (not row["request_due"] or match.group(3)!=hashlib.sha256(row["request_due"].encode()).hexdigest()[:10]):
            return True
        ismanager=actor in managers(self.s)
        if action=="open" and private and (ismanager or row["user_id"]==actor or
                (compact() and self.role(actor) and not row["user_id"] and self.shift_mode(n)=="claim" and self.attendance().get(actor,("",""))[0]=="present")):
            card,markup=self.card(row,True)
            self.queue(f"personal:card:{update}",actor,card,markup,raw=True)
        elif compact() and action=="choose" and ismanager and row["status"] in {"pending","approved"} and not row["reported_at"]:
            if actor==self.s.owner_user_id or ready(self.db,actor):
                oid=self.queue(f"personal:choose:{update}",actor,f"Выбери исполнителя задачи #{n}:",{"inline_keyboard":self.roster_buttons(n)})
                if oid: self.db.execute("INSERT OR REPLACE INTO r14_assign_menus VALUES(?,?,?,?)",(n,actor,row["revision"],oid))
            return True
        elif compact() and action=="take" and row["status"]=="approved" and not row["user_id"] and self.shift_mode(n)=="claim" and self.role(actor):
            if self.attendance().get(actor,("",""))[0]=="present":
                self.assign(n,actor,row["assigned_by"],True)
                self.db.execute("UPDATE r14_tasks SET accepted_at=CURRENT_TIMESTAMP WHERE item_id=?",(n,))
                self.manager._history(n,"r14_claim",actor,"Принял задачу смены")
                self.owner_progress(self.task(n),"Исполнитель определён","Сотрудник взял задачу смены в работу.",self.task(n)["revision"])
            return True
        elif action in {"artem","ilya","approve","reject","close","return","approve_due","reject_due","pick","shift","claimshift"}:
            if not ismanager: return True
            if compact() and action in {"pick","shift","claimshift"} and row["status"] in {"pending","approved"} and not row["reported_at"]:
                if row["user_id"]:
                    menu=self.db.execute("SELECT m.revision,o.sent_message_id FROM r14_assign_menus m JOIN outgoing o ON o.id=m.outgoing_id WHERE m.item_id=? AND m.actor=?",(n,actor)).fetchone()
                    if not private or not menu or menu[0]!=row["revision"] or menu[1]!=(callback.get("message") or {}).get("message_id"): return True
                    self.db.execute("DELETE FROM r14_assign_menus WHERE item_id=? AND actor=?",(n,actor))
                if action=="pick":
                    uid=int(match.group(3),16) if match.group(3) else 0
                    if uid in self.team().values(): self.assign(n,uid,actor)
                else: self.assign_shift(n,actor,"auto" if action=="shift" else "claim")
            elif action in NAMES and row["status"] in {"pending","approved"} and not row["reported_at"]:
                self.assign(n,self.team()[action],actor)
            elif action in {"approve","reject"}:
                self.store.review(n,"pending","approved" if action=="approve" else "rejected",actor)
            elif action=="close" and row["reported_at"]:
                if self.store.review(n,"approved","done",actor) and actor!=self.s.owner_user_id:
                    self.owner_progress(self.task(n),"Задача закрыта","Отчёт принят руководителем.",update)
            elif action=="return" and row["status"]=="approved" and row["reported_at"]:
                self.db.execute("UPDATE task_details SET reported_at=NULL,report='',reported_by=NULL WHERE item_id=?",(n,))
                self.db.execute("UPDATE r14_tasks SET revision=revision+1,accepted_at=NULL WHERE item_id=?",(n,))
                self.db.execute("DELETE FROM r14_proofs WHERE item_id=?",(n,))
                self.manager._history(n,"r14_return",actor,"")
                if actor!=self.s.owner_user_id:self.owner_progress(self.task(n),"Возвращена на доработку","Руководитель не принял отчёт.",update)
            elif action in {"approve_due","reject_due"} and row["status"]=="approved" and row["request_due"]:
                if action=="approve_due":
                    self.db.execute("UPDATE task_details SET due_at_utc=? WHERE item_id=?",(row["request_due"],n))
                self.db.execute("UPDATE r14_tasks SET request_due='' WHERE item_id=?",(n,))
                self.manager._history(n,"r14_"+action,actor,row["request_due"])
                if actor!=self.s.owner_user_id:
                    self.owner_progress(self.task(n),"Срок изменён" if action=="approve_due" else "Перенос отклонён",
                                        _show_date(row["request_due"]),update)
            return True
        elif (compact() and action=="resolved" and row["status"]=="approved" and row["issue"]
                and not row["reported_at"] and (ismanager or row["user_id"]==actor)):
            self.db.execute("UPDATE r14_tasks SET issue='' WHERE item_id=?",(n,))
            self.manager._history(n,"r14_issue_resolved",actor,row["issue"])
            if actor!=self.s.owner_user_id:self.owner_progress(self.task(n),"Проблема решена","Отмечено сотрудником или руководителем: "+row["issue"],update)
            self.refresh()
        elif row["user_id"]==actor and row["status"]=="approved" and not row["reported_at"]:
            if action=="accept":
                self.db.execute("UPDATE r14_tasks SET accepted_at=COALESCE(accepted_at,CURRENT_TIMESTAMP) WHERE item_id=?",(n,))
                if not compact() or not row["accepted_at"]:
                    self.manager._history(n,"r14_accepted",actor,"")
            elif action in {"report","due","issue"} or (compact() and action=="progress"):
                if compact() and not private:
                    anchor=(callback.get("message") or {}).get("message_id")
                    self.db.execute("""INSERT OR REPLACE INTO r14_card_inputs(user_id,chat_id,item_id,anchor,action,revision)
                        VALUES(?,?,?,?,?,?)""",(actor,cid,n,anchor,action,row["revision"]))
                    self.refresh()
                    return True
                prompt={"report":"Пришли текстовый отчёт или фото (можно с подписью).","due":"Пришли новый срок ISO с часовым поясом, например 2026-12-03T18:00+03:00.","issue":"Опиши, что мешает выполнить задачу.","progress":"Сообщи существенный промежуточный результат."}[action]
                oid=self.queue(f"prompt:{update}",cid,f"#{n}. {prompt} В группе ответь именно на это сообщение.",reply=(callback.get("message") or {}).get("message_id"))
                if oid: self.db.execute("""INSERT INTO r14_inputs(user_id,chat_id,item_id,action,prompt_id)
                    VALUES(?,?,?,?,?) ON CONFLICT(user_id,chat_id) DO UPDATE SET item_id=excluded.item_id,
                    action=excluded.action,prompt_id=excluded.prompt_id,created_at=CURRENT_TIMESTAMP""",(actor,cid,n,action,oid))
        return True

    def recurring(self,now):
        local=now.astimezone(MSK);day=local.date().isoformat()
        for row in self.db.execute("SELECT * FROM r14_repeat WHERE active=1").fetchall():
            if local.strftime("%H:%M")<row["clock"] or day<row["start_day"]: continue
            if row["cadence"]=="weekly" and datetime.fromisoformat(row["start_day"]).weekday()!=local.weekday(): continue
            if self.db.execute("SELECT 1 FROM r14_occurrences WHERE repeat_id=? AND day=?",(row["id"],day)).fetchone(): continue
            update=-(2**62+int.from_bytes(hashlib.sha256(f"r14:{row['id']}:{day}".encode()).digest()[:7],"big"))
            finding=Finding(True,row["summary"],"operations","normal")
            n=self.store.create_item(update_id=update,chat_id=row["creator"],message_id=0,source_type="r14",text=row["summary"],finding=finding)
            self.remember_origin(n,row["creator"],row["creator"])
            self.manager.capture(n,finding,row["summary"])
            user=self.team().get(row["role"])
            self.assign(n,user,row["creator"],bool(user))
            self.store.review(n,"pending","approved",row["creator"])
            self.db.execute("INSERT INTO r14_occurrences VALUES(?,?,?)",(row["id"],day,n))

    def compact_reminders(self,now):
        """One digest per destination per hour, no assignment echoes in source group.
        Never send another chat's tasks to the wrong group. Undelivered private tasks
        are reported only to their original author."""
        day=now.astimezone(MSK).date().isoformat()
        hour=int(now.timestamp()//3600)
        batches={}
        present={u for u,(state,_) in self.attendance(now).items() if state=="present"}
        def add(target,key,text):
            if target is None or self.db.execute("SELECT 1 FROM r14_compact_notice WHERE key=?",(key,)).fetchone(): return
            batches.setdefault(target,[]).append((key,text))
        for row in self.task_rows():
            n,rev,u=row["id"],row["revision"],row["user_id"]
            if row["reported_at"]:continue
            summary=clean(row["summary"],100)
            source,_=self.origin(row)
            author=self.author(row)
            if not u:
                mode=self.shift_mode(n)
                candidates=(present if mode=="claim" else set(self.team().values()) if mode=="auto" else set()) & set(self.team().values())
                for uid in candidates:
                    if ready(self.db,uid):
                        add(uid,f"{mode}:{n}:{rev}:{uid}:{day}",f"#{n} — "+("свободная задача смены: " if mode=="claim" else "ожидает подтверждения явки: ")+summary)
                continue
            private_ready=ready(self.db,u)
            if private_ready:
                add(u,f"assigned:{n}:{rev}:{u}",f"#{n} — назначено: {summary}")
            elif source not in task_groups(self.s):
                add(author,f"undelivered:{n}:{rev}:{u}",f"#{n} — исполнителю нужно открыть личку JACK (/start).")
            if row["due_at_utc"]:
                due=datetime.strptime(row["due_at_utc"],"%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                remaining=(due-now).total_seconds()
                phase="soon" if 0<remaining<=3600 else "late" if remaining<=-1800 else ""
                if phase:
                    target=u if private_ready else source if source in task_groups(self.s) else author
                    add(target,f"{phase}:{n}:{rev}:{row['due_at_utc']}:{u}",f"#{n} — {self.name(u)}: "+("срок менее часа" if phase=="soon" else "просрочено"))
                if remaining<=-86400:
                    add(author,f"overdue:{n}:{rev}:{day}",f"#{n} — просрочка более суток: {summary}")
            if now.astimezone(MSK).hour>=13 and now.astimezone(MSK).hour<14 and private_ready:
                add(u,f"daily:{n}:{rev}:{u}:{day}",f"#{n} — открытая задача: {summary}")
        for target,items in batches.items():
            key=f"compact-digest:{target}:{hour}"
            # Preserve pending information for next hour instead of sending a second message.
            if self.db.execute("SELECT 1 FROM outgoing WHERE event_key=?",("r14:"+("group:" if target<0 else "personal:")+key,)).fetchone():continue
            selected=items[:20]
            text="📋 Задачи — обновления\n"+"\n".join(x[1] for x in selected)+"\nОткрой /tasks для полного списка."
            oid=self.queue(("group:" if target<0 else "personal:")+key,target,text)
            if oid:
                self.db.executemany("INSERT OR IGNORE INTO r14_compact_notice(key) VALUES(?)",[(x[0],) for x in selected])

    def remind(self,now):
        local=now.astimezone(MSK);day=local.date().isoformat()
        statuses=self.attendance(now)
        from .agent_workflows import enabled as local_intents_enabled
        if 14<=local.hour<15:
            missing=[u for u in self.team().values() if statuses.get(u,("",""))[0] not in {"present","late","left"}]
            if local_intents_enabled() and missing and len(missing)<len(self.team()):
                for chat in self.s.task_suggestion_chat_ids:
                    self.queue(f"attendance:ask:{chat}:{day}",chat,
                        ", ".join(self.name(u) for u in missing)+", подтверди явку. Если опаздываешь — сообщи время прибытия.")
            elif (not local_intents_enabled() or missing) and not any(state in {"present","late"} for state,_ in statuses.values()):
                for chat in self.s.task_suggestion_chat_ids:
                    self.queue(f"attendance:ask:{chat}:{day}",chat,
                        "Кто сегодня на смене? Отпишитесь, кто уже на месте. Если опаздываете — через сколько будете?")
            if local.minute>=20 and not any(state=="present" for state,_ in statuses.values()):
                self.queue(f"private:attendance:{day}",self.s.owner_user_id,f"{local:%H:%M} МСК: пока никто не подтвердил присутствие.\n"+self.shift_text(now,include_sources=True))
        if compact():
            self.compact_reminders(now)
            return
        def notify(row,key,text):
            user=row["user_id"]
            if not user: return
            keys=(f"r14:personal:reminder:{key}:{user}",f"r14:group:reminder:{key}:{user}")
            if self.db.execute("SELECT 1 FROM outgoing WHERE event_key IN (?,?)",keys).fetchone():
                return
            if ready(self.db,user):
                self.queue(f"personal:reminder:{key}:{user}",user,text,
                           _markup([_button(f"Открыть #{row['id']}",f"r14:open:{row['id']}")]) if key.startswith("assigned:") else None)
            else:
                chat,_=self.origin(row)
                if chat in task_groups(self.s):
                    self.queue(f"group:reminder:{key}:{user}",chat,self.mention(user)+", "+esc(text),raw=True)
                elif key.startswith("assigned:"):
                    target=self.author(row)
                    if target is not None:
                        self.queue(f"private:undelivered:{row['id']}:{row['revision']}",target,
                                   f"Задача #{row['id']} сохранена. Исполнителю нужно открыть личку JACK и нажать /start. В группы не публикую.")
        active=self.task_rows()
        for row in active:
            if not row["user_id"] or row["reported_at"]: continue
            n=row["id"];rev=row["revision"]
            notify(row,f"assigned:{n}:{rev}",f"Назначена задача #{n}: {row['summary'][:180]}. Срок: {_show_date(row['due_at_utc'])}.")
            if not row["due_at_utc"]: continue
            due=datetime.strptime(row["due_at_utc"],"%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            remaining=(due-now).total_seconds()
            if 0<remaining<=3600:
                notify(row,f"soon:{n}:{rev}:{row['due_at_utc']}",f"До срока задачи #{n} осталось не более часа.")
            if remaining<=-1800:
                notify(row,f"late:{n}:{rev}:{row['due_at_utc']}",f"Задача #{n} просрочена. Укажи причину и новый срок в карточке.")
            if remaining<=-86400:
                target=self.author(row)
                if target is not None:
                    self.queue(f"private:overdue:{n}:{rev}:{target}:{day}",target,f"Просрочка более суток: #{n} {row['summary'][:200]}, {self.name(row['user_id'])}.")
        if local.hour==13 and local.minute>=30:
            for uid in self.team().values():
                rows=[r for r in active if r["user_id"]==uid and not r["reported_at"]]
                if rows:
                    if ready(self.db,uid):
                        notify(rows[0],f"daily:{day}", "Незакрытые задачи: "+", ".join(f"#{r['id']}" for r in rows[:25])+". Открой /tasks.")
                    else:
                        for chat in task_groups(self.s):
                            scoped=[r for r in rows if self.visible(r,chat)]
                            if scoped:
                                notify(scoped[0],f"daily:{day}:{chat}", "Незакрытые задачи этого чата: "+", ".join(f"#{r['id']}" for r in scoped[:25])+". Открой /tasks.")

    def tick(self,now=None):
        if not self.active() or not self.s.sending_enabled: return
        now=now or datetime.now(timezone.utc)
        with self.db:
            self.recurring(now)
            self.sync(now)
            self.refresh()
            self.remind(now)
            self.db.execute("DELETE FROM r14_dialogue WHERE created_at<datetime('now','-30 days')")
            self.db.execute("DELETE FROM r14_inputs WHERE created_at<datetime('now','-30 minutes')")
            self.db.execute("DELETE FROM r14_card_inputs WHERE created_at<datetime('now','-30 minutes')")
            self.db.execute("DELETE FROM r14_attendance_query WHERE created_at<datetime('now','-30 minutes')")
