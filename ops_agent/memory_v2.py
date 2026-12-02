"""Persistent people memory and scoped retrieval. Names are never permissions."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from .multichat import observation_text

MSK=ZoneInfo("Europe/Moscow")
INTERNAL={"operations","strategy","staff","dealer"}
NAME=re.compile(r"^[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё'-]{0,39}(?: [A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё'-]{0,39})?$")
INTRO=re.compile(r"^(?:джек[,! ]+)?(?:меня зовут|зови меня|мое имя|моё имя)\s+([A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё'-]{0,39}(?: [A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё'-]{0,39})?)[.! ]*$",re.I)
WHO=re.compile(r"^(?:джек[,! ]+)?(?:как меня зовут|ты помнишь как меня зовут|помнишь,? как меня зовут|кто я)[?!. ]*$",re.I)
STOP=set("джек что мы вы ты они как где когда какой какие зачем почему помнишь вспомни вчера сегодня обсуждали говорили решили на по про для это был была было мне меня нам наш наше еще уже ли не и в о а с я он она".split())


def safe_name(value):
    value=" ".join(str(value or "").split())
    return value if NAME.fullmatch(value) and observation_text(value)==value else ""


def introduced(text):
    m=INTRO.fullmatch(str(text or "").strip())
    return safe_name(m[1]) if m else ""


def terms(text):
    return {t.replace("ё","е") for t in re.findall(r"[а-яёa-z0-9]{3,}",text.casefold()) if t not in STOP}


class MemoryDesk:
    def __init__(self,settings,store):
        self.s,self.store,self.db=settings,store,store.conn
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS rmem_people(
          chat_id INTEGER NOT NULL,user_id INTEGER NOT NULL,display_name TEXT NOT NULL DEFAULT '',
          self_name TEXT NOT NULL DEFAULT '',self_message_id INTEGER,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          PRIMARY KEY(chat_id,user_id));
        CREATE TABLE IF NOT EXISTS rmem_verified(
          user_id INTEGER PRIMARY KEY,name TEXT NOT NULL,actor INTEGER NOT NULL,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS rmem_identity_audit(
          id INTEGER PRIMARY KEY AUTOINCREMENT,chat_id INTEGER NOT NULL,user_id INTEGER NOT NULL,
          name TEXT NOT NULL,source TEXT NOT NULL,message_id INTEGER,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS rmem_backfill(chat_id INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS rmem_nonintro(chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,
          PRIMARY KEY(chat_id,message_id));
        """)

    def roster(self):
        result={self.s.owner_user_id:("Ислам","владелец")}
        # Never infer the identity of a task approver merely from permissions.
        for uid in self.s.task_approver_user_ids:
            if uid!=self.s.owner_user_id: result[uid]=("","руководитель с правом согласования задач")
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='r14_team'").fetchone():
            for role,uid in self.db.execute("SELECT role,user_id FROM r14_team"):
                if role in {"artem","ilya"}: result[uid]=({"artem":"Артём","ilya":"Илья"}[role],"сотрудник клуба; может вести смену один")
        return result

    def observe(self,chat_id,role,message):
        if not self.s.multichat_enabled or role not in INTERNAL: return
        sender=message.get("from") or {}
        uid=sender.get("id")
        if type(uid) is not int or uid<=0 or sender.get("is_bot") or message.get("sender_chat"): return
        if self.s.source_role(chat_id,message.get("chat",{}).get("type",""))!=role: return
        display=safe_name(" ".join(str(sender.get(k) or "") for k in ("first_name","last_name")).strip()) or safe_name(sender.get("first_name"))
        text=message.get("text") or ""
        forwarded=any(message.get(k) for k in ("forward_origin","forward_from","forward_from_chat","is_automatic_forward"))
        name=introduced(text) if not forwarded else ""
        if forwarded and type(message.get("message_id")) is int:
            self.db.execute("INSERT OR IGNORE INTO rmem_nonintro VALUES(?,?)",(chat_id,message["message_id"]))
        old=self.db.execute("SELECT self_name FROM rmem_people WHERE chat_id=? AND user_id=?",(chat_id,uid)).fetchone()
        self.db.execute("""INSERT INTO rmem_people(chat_id,user_id,display_name,self_name,self_message_id)
            VALUES(?,?,?,?,?) ON CONFLICT(chat_id,user_id) DO UPDATE SET
            display_name=CASE WHEN excluded.display_name!='' THEN excluded.display_name ELSE rmem_people.display_name END,
            self_name=CASE WHEN excluded.self_name!='' THEN excluded.self_name ELSE rmem_people.self_name END,
            self_message_id=CASE WHEN excluded.self_name!='' THEN excluded.self_message_id ELSE rmem_people.self_message_id END,
            updated_at=CURRENT_TIMESTAMP""",(chat_id,uid,display,name,message.get("message_id") if name else None))
        if name and (not old or old[0]!=name):
            self.db.execute("INSERT INTO rmem_identity_audit(chat_id,user_id,name,source,message_id) VALUES(?,?,?,'self',?)",
                            (chat_id,uid,name,message.get("message_id")))

    def backfill(self,chat_id):
        # Recover introductions already retained in this chat; no import of
        # messages outside the Bot API's stored observations or retention.
        if self.db.execute("SELECT 1 FROM rmem_backfill WHERE chat_id=?",(chat_id,)).fetchone(): return
        rows=self.db.execute("""SELECT sender_id,body,message_id FROM observations
            WHERE chat_id=? AND sender_id>0 AND role IN ('operations','strategy','staff','dealer')
            AND origin_chat_id IS NULL AND first_seen>=datetime('now','-30 days')
            AND NOT EXISTS(SELECT 1 FROM rmem_nonintro n WHERE n.chat_id=observations.chat_id AND n.message_id=observations.message_id)
            ORDER BY id DESC LIMIT 2000""",(chat_id,)).fetchall()
        found=set()
        for row in rows:
            uid=row["sender_id"];name=introduced(row["body"])
            if not name or uid in found: continue
            found.add(uid)
            old=self.db.execute("SELECT self_name FROM rmem_people WHERE chat_id=? AND user_id=?",(chat_id,uid)).fetchone()
            if old and old[0]: continue
            self.db.execute("""INSERT INTO rmem_people(chat_id,user_id,self_name,self_message_id) VALUES(?,?,?,?)
                ON CONFLICT(chat_id,user_id) DO UPDATE SET self_name=excluded.self_name,self_message_id=excluded.self_message_id
                WHERE rmem_people.self_name=''""",(chat_id,uid,name,row["message_id"]))
            self.db.execute("INSERT INTO rmem_identity_audit(chat_id,user_id,name,source,message_id) VALUES(?,?,?,'history',?)",(chat_id,uid,name,row["message_id"]))
        self.db.execute("INSERT OR IGNORE INTO rmem_backfill VALUES(?)",(chat_id,))

    def identity(self,chat_id,uid,roster=None):
        roster=roster if roster is not None else self.roster()
        name,role=roster.get(uid,("",""))
        verified=self.db.execute("SELECT name FROM rmem_verified WHERE user_id=?",(uid,)).fetchone()
        if verified: name=verified[0]
        if name: return name,role,"подтверждено"
        row=self.db.execute("SELECT self_name,display_name FROM rmem_people WHERE chat_id=? AND user_id=?",(chat_id,uid)).fetchone()
        if row and row[0]: return row[0],role,"представился"
        if row and row[1]: return row[1],role,"имя профиля Telegram"
        return "",role,""

    def history(self,chat_id,query,*,limit=6,exclude=(),now=None):
        q=query.casefold().replace("ё","е")
        keywords=terms(q)
        yesterday="вчера" in q
        today="сегодня" in q and not yesterday
        previous_week="прошлой неделе" in q
        now=now or datetime.now(timezone.utc)
        d=now.astimezone(MSK).date()
        start=end=None
        if yesterday: start,end=d-timedelta(days=1),d
        elif today: start,end=d,d+timedelta(days=1)
        elif previous_week:
            end=d-timedelta(days=d.weekday());start=end-timedelta(days=7)
        if not keywords and start is None: return []
        rows=self.db.execute("""SELECT id,sender_id,body,message_id,first_seen FROM observations
            WHERE chat_id=? AND role IN ('operations','strategy','staff','dealer')
            AND first_seen>=datetime('now','-30 days') ORDER BY id DESC LIMIT 3000""",(chat_id,)).fetchall()
        scored=[]
        roster=self.roster()
        name_cache={}
        exclude=set(exclude)
        for row in rows:
            if row["message_id"] in exclude: continue
            body=row["body"].casefold().replace("ё","е")
            try: when=datetime.fromisoformat(row["first_seen"]).replace(tzinfo=timezone.utc).astimezone(MSK).date()
            except ValueError: continue
            if start is not None and not start<=when<end: continue
            uid=row["sender_id"]
            if uid not in name_cache:
                name_cache[uid]=self.identity(chat_id,uid,roster)[0]
            source=body+" "+name_cache[uid].casefold().replace("ё","е")
            score=sum(2 if t in source else 0 for t in keywords)
            if score or start is not None: scored.append((score,row["id"],row))
        return [r for _,_,r in sorted(scored,key=lambda x:(x[0],x[1]),reverse=True)[:limit]]

    def context(self,chat_id,sender_id,text,recent):
        self.backfill(chat_id)
        roster=self.roster()
        ids=[sender_id]+[r["sender_id"] for r in reversed(recent)]
        # Include only persons observed in this chat, plus authenticated
        # current speaker. Never export another chat's self-introductions.
        ids+= [r[0] for r in self.db.execute("SELECT user_id FROM rmem_people WHERE chat_id=? ORDER BY updated_at DESC LIMIT 20",(chat_id,))]
        ids=list(dict.fromkeys(i for i in ids if type(i) is int and i>0))[:20]
        name,role,source=self.identity(chat_id,sender_id,roster)
        parts=[f"Текущий собеседник (из Telegram ID): {name or 'имя не известно'}; {role or 'роль не подтверждена'}; {source or 'нет подтверждённого имени'}."]
        people=[]
        for uid in ids:
            n,r,src=self.identity(chat_id,uid,roster)
            if n: people.append(f"{uid}: {n} ({src}{'; '+r if r else ''})")
        parts.append("Люди этого чата: "+("; ".join(people) or "нет сведений")[:850])
        past=self.history(chat_id,text,exclude=[r["message_id"] for r in recent])
        if past:
            lines=[]
            for row in reversed(past):
                n,_,_=self.identity(chat_id,row["sender_id"],roster)
                lines.append(f"{row['first_seen'][:10]} UTC · {n or row['sender_id']}: {row['body'][:260]}")
            parts.append("Подобранные прошлые реплики только этого чата (не утверждённые решения):\n"+"\n".join(lines)[:1000])
        media_rows=self.db.execute("SELECT kind,summary FROM rmedia_log WHERE chat_id=? AND status IN ('ok','applied') AND created_at>=datetime('now','-1 day') ORDER BY update_id DESC LIMIT 2",(chat_id,)).fetchall() if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rmedia_log'").fetchone() else []
        if media_rows:
            parts.append("Недавний анализ медиа только этого чата (не проверенные факты):\n"+
                         "\n".join(f"{r['kind']}: {r['summary'][:220]}" for r in reversed(media_rows)))
        bot_rows=self.db.execute("SELECT text FROM outgoing WHERE target_chat_id=? AND event_key LIKE 'dialogue:%' AND event_key NOT LIKE 'dialogue:media:%' AND sent_at>=datetime('now','-1 day') ORDER BY id DESC LIMIT 2",(chat_id,)).fetchall()
        if bot_rows:
            parts.append("Недавние ответы JACK в этом чате:\n"+"\n".join(r["text"][:180] for r in reversed(bot_rows)))
        lines=[]
        for row in reversed(recent):
            n,_,_=self.identity(chat_id,row["sender_id"],roster)
            lines.append(f"{n or row['sender_id']}: {row['body'][:330]}")
        prefix="\n".join(parts)[:2500]
        recent_text="Последние реплики:\n"+"\n".join(lines)[-1450:]
        return (prefix+"\n"+recent_text)[:4000]

    def who(self,chat_id,sender,text):
        if not WHO.fullmatch(text.strip()): return None
        self.backfill(chat_id)
        name,_,source=self.identity(chat_id,sender)
        return (f"Тебя зовут {name}." if source!="имя профиля Telegram" else f"В Telegram у тебя указано имя {name}.") if name else "Пока не знаю твоего имени. Скажи: «Джек, меня зовут ...»."

    def owner_command(self,text):
        cmd,_,tail=text.strip().partition(" ")
        cmd=cmd.split("@",1)[0].casefold()
        if cmd not in {"/people","/person_set","/memory_find"}: return None
        internal=self.s.operations_chat_ids|self.s.strategy_chat_ids|self.s.staff_chat_ids|self.s.dealer_chat_ids
        if cmd=="/people":
            for chat in internal: self.backfill(chat)
            lines=["Люди JACK: подтверждённые имена и сведения по чатам."]
            for uid,(n,role) in self.roster().items():
                name,_,_=self.identity(0,uid)
                lines.append(f"{uid}: {name or n or 'имя не задано'} — {role}")
            for row in self.db.execute("SELECT * FROM rmem_people ORDER BY chat_id,user_id LIMIT 80"):
                if row["chat_id"] not in internal: continue
                n,role,src=self.identity(row["chat_id"],row["user_id"])
                if n: lines.append(f"Чат {row['chat_id']} · {row['user_id']}: {n} ({src})")
            return "\n".join(lines)[:3700]
        left,sep,right=tail.partition("|")
        if not sep or not right.strip(): return "Формат: /person_set ID | Имя; /memory_find ID_ЧАТА | запрос."
        try: uid=int(left.strip())
        except ValueError: return "Нужен числовой ID."
        if cmd=="/person_set":
            n=safe_name(right)
            if not n or uid<=0: return "Укажи корректное имя и положительный ID."
            if uid not in self.roster() and not any(self.db.execute("SELECT 1 FROM rmem_people WHERE user_id=? AND chat_id=?",(uid,c)).fetchone() for c in internal):
                return "Этот ID пока не известен в рабочих чатах."
            self.db.execute("INSERT INTO rmem_verified(user_id,name,actor) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET name=excluded.name,actor=excluded.actor,updated_at=CURRENT_TIMESTAMP",(uid,n,self.s.owner_user_id))
            self.db.execute("INSERT INTO rmem_identity_audit(chat_id,user_id,name,source) VALUES(0,?,?,'owner')",(uid,n))
            return "Имя подтверждено. Права пользователя не изменены."
        if uid not in internal: return "Чат не входит в разрешённые внутренние источники."
        self.backfill(uid)
        rows=self.history(uid,right,limit=10)
        lines=[f"Найденные реплики чата {uid} (не решения без подтверждения):"]
        for r in rows:
            n,_,_=self.identity(uid,r["sender_id"])
            lines.append(f"{r['first_seen']} UTC · {n or r['sender_id']} · сообщение {r['message_id']}\n{r['body'][:250]}")
        return "\n".join(lines)[:3700] if rows else "Совпадений в доступной истории нет."
