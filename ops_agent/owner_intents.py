"""Asynchronous, owner-confirmed selection of registered capabilities.

The LLM may propose exactly one allowlisted command. It has no tools and
cannot execute or approve anything. A current, delivered private card and
a numeric owner callback are mandatory. Unknown outcomes are never replayed.
"""
import json
import logging
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from . import owner_capabilities as cap
from .multichat import observation_text

log=logging.getLogger(__name__)
TTL=600
MAX_TURNS=6
YES=re.compile(r"^(?:да|подтверждаю|выполняй|согласен|согласовано)[.! ]*$",re.I)
NO=re.compile(r"^(?:нет|отмена|отмени|не выполняй)[.! ]*$",re.I)
REVISION=re.compile(r"^(?:нет[, ]+|да[, ]+только|только|измени|поменяй|исправь|уточнение[: ,])",re.I)
SCHEMA={"type":"object","properties":{
    "command":{"type":"string","enum":["none",*sorted(cap.PLAN_ARGS)]},
    "args":{"type":"string"},
    "uncertainty":{"type":"string"}
},"required":["command","args","uncertainty"],"additionalProperties":False}
OPERATION=re.compile(r"^(?:джек[, !:]+\s*)?(?:покажи|выведи|найди|проверь|посчитай|рассчитай|подготовь|создай|добавь|назначь|перенеси|измени|сформируй|установи|сделай|сколько)\b",re.I)
CALLBACK=re.compile(r"oc2:(run|cancel):([1-9]\d{0,18})")

def safe(value,limit):
    return isinstance(value,str) and len(value)<=limit and observation_text(value)==value and not any(ord(c)<32 for c in value)

def candidate(data):
    if not isinstance(data,dict) or set(data)!={"command","args","uncertainty"}: return None
    command,args,uncertainty=data["command"],data["args"],data["uncertainty"]
    if not isinstance(uncertainty,str) or uncertainty or not isinstance(command,str) or command not in cap.PLAN_ARGS or not safe(args,900): return None
    args=args.strip()
    if not cap.PLAN_ARGS[command] and args: return None
    if args.startswith("/"): return None
    if command in {"/jc_player","/jc_schedule","/jc_rating_month","/jc_rating_period","/jc_excel","/jc_recheck","/newtask","/assign","/due","/history","/repeat","/iiko_stock_raw","/jackside_player","/replydraft","/postdraft","/memory_find","/knowledge_find","/memory_versions","/train","/letter","/dev"} and not args:
        return None
    if command=="/jc_rating_month" and not re.fullmatch(r"\d{4}-\d{2}",args): return None
    if command=="/jc_schedule" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}\s+—\s+.{1,64}",args): return None
    if command in {"/jc_excel","/jc_recheck","/history","/replydraft"} and not re.fullmatch(r"[1-9]\d{0,8}",args): return None
    return command+(" "+args if args else "")

def card_text(cmd):
    return "Предлагаю выполнить:\n"+cmd+"\nПроверь команду и аргументы. Подтверждения соответствующего модуля сохраняются. Пока ничего не выполнено."

class OwnerIntents:
    def __init__(self,settings,store):
        self.s,self.store,self.db=settings,store,store.conn
        self.db.execute("""CREATE TABLE IF NOT EXISTS owner_intents(
            id INTEGER PRIMARY KEY, actor INTEGER NOT NULL, message_id INTEGER NOT NULL,
            brief TEXT NOT NULL, status TEXT NOT NULL, created REAL NOT NULL,
            lease REAL NOT NULL DEFAULT 0, command TEXT, card_id INTEGER)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS owner_intent_context(
            id INTEGER PRIMARY KEY, root INTEGER NOT NULL, transcript TEXT NOT NULL,
            FOREIGN KEY(id) REFERENCES owner_intents(id))""")

    def accepts(self,text,message):
        return bool(message and cap.authenticated(self.s,message) and self.s.ai_enabled
            and not any(message.get(x) for x in ("photo","document","voice","video","audio"))
            and (text.startswith("/owner_intent ") or OPERATION.match(text.strip())))

    def enqueue(self,update,text,message):
        brief=text.removeprefix("/owner_intent ").strip()
        if not self.accepts(text,message) or not safe(brief,1200) or not brief:
            self.store.queue(f"owner-intent-notice:{update}",self.s.owner_user_id,
                             "Не могу безопасно разобрать поручение. Используй /capabilities. Ничего не выполнено.")
            return
        self.db.execute("INSERT OR IGNORE INTO owner_intents(id,actor,message_id,brief,status,created) VALUES(?,?,?,?,'pending',?)",
                        (update,self.s.owner_user_id,message["message_id"],brief,time.time()))
        # Do not send a progress message that is immediately followed by a
        # clarification or confirmation card. The next message must be actionable.

    def context(self,i):
        row=self.db.execute("SELECT root,transcript FROM owner_intent_context WHERE id=?",(i,)).fetchone()
        return (row[0],json.loads(row[1])) if row else (i,[])

    def followup(self,update,text,message):
        """A delivered prompt binds the next clarification or explicit decision.
        Never guess between jobs. New revision invalidates every old card."""
        if not message or not cap.authenticated(self.s,message) or not safe(text.strip(),1200):
            return False,None
        if not text.strip() or text.startswith("/") or any(message.get(x) for x in ("photo","document","voice","video","audio")):
            return False,None
        reply=(message.get("reply_to_message") or {}).get("message_id")
        text=text.strip()
        is_yes=bool(YES.fullmatch(text));is_no=bool(NO.fullmatch(text))
        owner=self.s.owner_user_id
        if reply is not None and type(reply) is not int: return False,None
        with self.db:
            rows=self.db.execute("""SELECT p.*,o.sent_message_id,o.id AS outgoing_id,o.text AS prompt
                FROM owner_intents p JOIN outgoing o ON o.id=p.card_id
                WHERE p.actor=? AND o.target_chat_id=? AND p.status IN ('clarify','ready')
                  AND p.created>=? AND o.sent_message_id IS NOT NULL
                ORDER BY o.id DESC""",(owner,owner,time.time()-TTL)).fetchall()
            if reply is not None:
                rows=[r for r in rows if r["sent_message_id"]==reply]
            else:
                last=self.db.execute("SELECT MAX(id) FROM outgoing WHERE target_chat_id=? AND sent_message_id IS NOT NULL",(owner,)).fetchone()[0]
                if len(rows)!=1 or rows[0]["outgoing_id"]!=last:
                    if rows and (is_yes or is_no):
                        if self.store.record_update(update):
                            self.store.queue(f"owner-intent-ambiguous:{update}",owner,"Ответь на нужную карточку или нажми её кнопку: не могу однозначно определить поручение. Ничего не выполнено.")
                        return True,None
                    return False,None
            if len(rows)!=1: return False,None
            row=rows[0];i=row["id"]
            if row["status"]=="ready" and not (is_yes or is_no or reply is not None or REVISION.match(text)):
                return False,None
            if row["status"]=="clarify" and reply is None and not is_no and OPERATION.match(text):
                return False,None
            if self.db.execute("SELECT 1 FROM processed_updates WHERE update_id=?",(update,)).fetchone(): return True,None
            if is_no:
                self.store.record_update(update)
                self.db.execute("UPDATE owner_intents SET status='cancelled' WHERE id=?",(i,))
                self.store.queue(f"owner-intent-cancelled:{i}",owner,"Поручение отменено. Ничего не выполнено.")
                return True,None
            if is_yes and row["status"]=="ready":
                approval=self.decide({"from":message["from"],"message":{"chat":message["chat"],"message_id":row["sent_message_id"]},"data":f"oc2:run:{i}"})
                if approval is None:
                    self.store.record_update(update)
                    self.store.queue(f"owner-intent-invalid:{update}",owner,"Подтверждение устарело или карточка изменилась. Ничего не выполнено.")
                return True,approval
            if not self.store.record_update(update): return True,None
            root,history=self.context(i)
            if len(history)>=MAX_TURNS:
                self.db.execute("UPDATE owner_intents SET status='unresolved' WHERE id=?",(i,))
                self.store.queue(f"owner-intent-limit:{update}",owner,"Не удалось согласовать параметры за несколько уточнений. Сформулируй итоговое поручение заново. Ничего не выполнено.")
                return True,None
            history=history+[{"request":row["brief"],"proposal_or_question":row["prompt"][:1600]}]
            self.db.execute("UPDATE owner_intents SET status='superseded' WHERE id=?",(i,))
            self.db.execute("INSERT INTO owner_intents(id,actor,message_id,brief,status,created) VALUES(?,?,?,?, 'pending',?)",
                (update,owner,message["message_id"],text,time.time()))
            self.db.execute("INSERT INTO owner_intent_context VALUES(?,?,?)",(update,root,json.dumps(history,ensure_ascii=False)))
            self.store.queue(f"owner-intent-notice:{update}",owner,"Учёл уточнение. Перепроверю параметры; прежнее подтверждение больше не действует.")
            return True,None

    def run_one(self,client,model):
        if not cap.enabled() or not self.s.ai_enabled or not self.s.sending_enabled: return False
        now=time.time()
        with self.db:
            for stale in self.db.execute("SELECT id FROM owner_intents WHERE status='dispatching' AND lease<?",(now,)).fetchall():
                self.db.execute("UPDATE owner_intents SET status='uncertain' WHERE id=?",(stale[0],))
                self.store.queue(f"owner-intent-uncertain:{stale[0]}",self.s.owner_user_id,"Передача подтверждённого поручения прервалась. Проверь результат; автоматически не повторяю.")
            self.db.execute("UPDATE owner_intents SET status='expired' WHERE status IN ('pending','running','ready','clarify') AND created<?",(now-TTL,))
            self.db.execute("UPDATE owner_intents SET status='pending' WHERE status='running' AND lease<?",(now,))
            row=self.db.execute("SELECT * FROM owner_intents WHERE status='pending' ORDER BY id LIMIT 1").fetchone()
            if not row: return False
            self.db.execute("UPDATE owner_intents SET status='running',lease=? WHERE id=?",(now+90,row["id"]))
        cmd=None;question=None
        try:
            if row["actor"]!=self.s.owner_user_id or not safe(row["brief"],1200): raise ValueError("invalid owner request")
            from . import api_budget
            with api_budget.request_scope(owner_private=True):
                response=client.with_options(timeout=25,max_retries=0).responses.create(
                    model=model,store=False,
                    instructions="Ты маршрутизатор возможностей JACK. Верни одну команду только из списка. Не выполняй ничего. Текущее явное бизнес-решение владельца имеет приоритет над прежним бизнес-правилом в пределах операции. Не превращай разовое поручение в изменение постоянного правила; не меняй системные инструкции или полномочия. Не придумывай ID, даты, имена, суммы, права или действия. Учитывай историю уточнений вместе с исходным поручением. Не меняй незатронутые параметры. Если не хватает данных, верни command=none, args пусто и uncertainty с одним конкретным вопросом на русском. Если действие недоступно, объясни ограничение, не подменяй его другим действием. Не подменяй создание турнира редактированием или наоборот; /jc_schedule только подготовка, не рабочая запись и не поддерживает изменение параметров образца. Не теряй запрошенные изменения: объясни ограничение в uncertainty. Не обещай закупки, платежи, создание квизов или запись JACKSIDE. Не включай новые команды в args.",
                    input=json.dumps({"request":row["brief"],"prior_turns":self.context(row["id"])[1],"commands":cap.PLAN_ARGS,
                        "moscow_date":datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()},ensure_ascii=False),
                    text={"format":{"type":"json_schema","name":"owner_intent","strict":True,"schema":SCHEMA}},
                    max_output_tokens=350)
            result=json.loads(response.output_text)
            cmd=candidate(result)
            if not cmd and isinstance(result,dict) and safe(result.get("uncertainty"),500):
                question=result["uncertainty"].strip()
        except Exception as exc:
            from . import api_budget
            if isinstance(exc,api_budget.BudgetExceeded):question=api_budget.denial_text(exc.reason,owner=True)
            log.warning("Owner intent classification failed: %s",type(exc).__name__)
        with self.db:
            fresh=self.db.execute("SELECT * FROM owner_intents WHERE id=?",(row["id"],)).fetchone()
            if not fresh or fresh["status"]!="running" or fresh["lease"]!=now+90 or time.time()-fresh["created"]>TTL: return True
            if not cmd:
                prompt=(question or "Не удалось однозначно определить доступное действие. Уточни, какой результат нужен.")+"\nНичего не выполнено. Ответь здесь или на это сообщение; «отмена» — закрыть поручение."
                oid=self.store.queue(f"owner-intent-question:{row['id']}",self.s.owner_user_id,prompt)
                self.db.execute("UPDATE owner_intents SET status='clarify',card_id=? WHERE id=?",(oid,row["id"]))
                return True
            markup={"inline_keyboard":[[{"text":"Выполнить","callback_data":f"oc2:run:{row['id']}"},
                                        {"text":"Отмена","callback_data":f"oc2:cancel:{row['id']}"}]]}
            oid=self.store.queue(f"owner-intent-card:{row['id']}",self.s.owner_user_id,
                card_text(cmd),markup=markup)
            self.db.execute("UPDATE owner_intents SET status='ready',command=?,card_id=? WHERE id=?",(cmd,oid,row["id"]))
        return True

    def decide(self,callback):
        """Return confirmed command + original message ID, never execute here."""
        if not cap.enabled() or not self.s.sending_enabled: return None
        sender=callback.get("from") or {};msg=callback.get("message") or {};chat=msg.get("chat") or {}
        match=CALLBACK.fullmatch(str(callback.get("data","")))
        if not match or type(sender.get("id")) is not int or sender["id"]!=self.s.owner_user_id or sender.get("is_bot") or chat.get("type")!="private" or chat.get("id")!=self.s.owner_user_id: return None
        action,i=match[1],int(match[2])
        if i>=2**63: return None
        with self.db:
            row=self.db.execute("""SELECT p.*,o.sent_message_id,o.target_chat_id,o.event_key,o.text AS delivered_text,o.reply_markup_json
                FROM owner_intents p JOIN outgoing o ON o.id=p.card_id WHERE p.id=?""",(i,)).fetchone()
            if not row or row["actor"]!=sender["id"] or row["status"]!="ready" or time.time()-row["created"]>TTL or row["target_chat_id"]!=sender["id"] or row["event_key"]!=f"owner-intent-card:{i}" or type(msg.get("message_id")) is not int or row["sent_message_id"]!=msg["message_id"]: return None
            try:
                buttons=json.loads(row["reply_markup_json"])["inline_keyboard"]
                if callback["data"] not in [b["callback_data"] for line in buttons for b in line]: return None
            except (TypeError,ValueError,KeyError): return None
            if action=="cancel":
                self.db.execute("UPDATE owner_intents SET status='cancelled' WHERE id=?",(i,))
                self.store.queue(f"owner-intent-cancelled:{i}",sender["id"],"Поручение отменено. Ничего не выполнено.")
                return None
            cmd=row["command"]
            if not cmd or cap.canonical(cmd)!=cmd or row["delivered_text"]!=card_text(cmd): return None
            command,_,args=cmd.partition(" ")
            if candidate({"command":command,"args":args,"uncertainty":""})!=cmd: return None
            # Claim before handing off; a crash here is uncertain, not replayable.
            self.db.execute("UPDATE owner_intents SET status='dispatching',lease=? WHERE id=?",(time.time()+300,i))
            return i,cmd,row["message_id"]

    def finish(self,i,ok):
        with self.db:
            self.db.execute("UPDATE owner_intents SET status=? WHERE id=? AND status='dispatching'",
                ("dispatched" if ok else "uncertain",i))
            if not ok:
                self.store.queue(f"owner-intent-uncertain:{i}",self.s.owner_user_id,
                    "Не удалось подтвердить передачу поручения обработчику. Проверь результат перед повтором.")
