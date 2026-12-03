"""Typed capabilities for goal-driven JACK. No shell, SQL, arbitrary URLs or
Telegram command interpreter is exposed to the model. Writes require runtime
approval and return a concrete domain receipt or a waiting dependency."""
from dataclasses import dataclass
from datetime import date,datetime,timedelta,timezone
import json
import re
import os
from .multichat import observation_text
from .owner_control import permitted_chats,fingerprint
from .jackclub.engine import MSK

class ToolBlocked(ValueError): pass
class UncertainWrite(RuntimeError): pass

def safe_text(v,limit):
    return isinstance(v,str) and 0<len(v.strip())<=limit and observation_text(v)==v and all(ord(c)>=32 or c in "\n\t" for c in v)

@dataclass(frozen=True)
class Field:
    kind:str
    limit:int=0
    choices:tuple=()
    optional:bool=False
    def validate(self,value):
        if self.kind=="text": return safe_text(value,self.limit)
        if self.kind=="int": return type(value) is int and 0<value<=self.limit
        if self.kind=="enum": return isinstance(value,str) and value in self.choices
        if self.kind=="date":
            try: return isinstance(value,str) and date.fromisoformat(value).isoformat()==value
            except ValueError: return False
        return False
    def schema(self):
        if self.kind=="int": return {"type":"integer","minimum":1,"maximum":self.limit}
        if self.kind=="enum": return {"type":"string","enum":list(self.choices)}
        if self.kind=="date": return {"type":"string","format":"date"}
        return {"type":"string","maxLength":self.limit}

@dataclass(frozen=True)
class Tool:
    name:str
    description:str
    effect:str
    fields:dict
    handler:str
    def schema(self):
        return {"name":self.name,"description":self.description,"effect":self.effect,
                "parameters":{"type":"object","properties":{k:f.schema() for k,f in self.fields.items()},
                "required":[k for k,f in self.fields.items() if not f.optional],"additionalProperties":False}}
    def validate(self,args):
        if not isinstance(args,dict) or not set(args)<=self.fields.keys(): raise ToolBlocked("Некорректные поля инструмента")
        if any((k not in args and not f.optional) or (k in args and not f.validate(args[k])) for k,f in self.fields.items()):
            raise ToolBlocked("Неполные или некорректные параметры инструмента")
        return args

T=lambda n,optional=False:Field("text",n,optional=optional)
I=lambda n=2**31-1,optional=False:Field("int",n,optional=optional)
E=lambda *v:Field("enum",choices=v)
D=Field("date")
TOOLS=(
 Tool("health","Локальное состояние служб и очередей; не проверяет доступность провайдера","read",{},"health"),
 Tool("tasks","Открытые поручения: ID, статус, исполнитель, срок, краткое содержание","read",{},"tasks"),
 Tool("staff","Список сотрудников и подтверждённое состояние смены","read",{},"staff"),
 Tool("knowledge","Поиск утверждённых правил клуба по ключевым словам","read",{"query":T(150)},"knowledge"),
 Tool("chats","Разрешённые внутренние чаты с ролями и ID. Данные комментариев по умолчанию отключены","read",{},"chats"),
 Tool("chat_history","Последние сохранённые сообщения конкретного разрешённого чата, не полный Telegram архив","read",{"chat":T(24),"limit":I(20,True)},"chat_history"),
 Tool("iiko_summary","Сводка iiko с отметками полноты и свежести, склад, закупочные цены или проводки; не чистая прибыль","read",{"kind":E("daily","stock","stock_raw","prices","finance"),"query":T(150,True)},"iiko_summary"),
 Tool("sales_period","Детерминированные агрегаты продаж iiko за период, конец исключён; при неполном покрытии только частичные данные","read",{"start":D,"end":D},"sales_period"),
 Tool("jackside_summary","Агрегаты покупок и погашений JC, не подтверждение фактической выдачи","read",{},"jackside_summary"),
 Tool("tournaments","Турниры Mini App за период по фактической дате МСК, конец исключён","read",{"start":D,"end":D,"title":T(64,True)},"tournaments"),
 Tool("tournament_details","Точные правила, особенности и параметры турнира Mini App по ID","read",{"id":I()},"tournament_details"),
 Tool("rating_period","Топ рейтинга Mini App за период; явно выбери учётный месяц или фактическую дату","read",{"start":D,"end":D,"basis":E("actual_date","rating_month")},"rating_period"),
 Tool("rating_jobs","Последние операции расчёта рейтинга: состояние, турнир, версия; без личных данных игроков","read",{},"rating_jobs"),
 Tool("schedule_preview","Подготовить параметры будущего турнира по проверенному аналогу. Не создаёт турнир в production; изменение параметров образца не поддерживается этим инструментом","read",{"day":D,"title":T(64)},"schedule_preview"),
 Tool("task_create","Создать поручение на сотрудника или смену. Подтверждение владельца обязательно; задача остаётся в штатном процессе согласования","write",{"assignee":T(40),"summary":T(350)},"task_create"),
 Tool("rating_start","Запустить штатный процесс расчёта завершённого турнира. Требуется подтверждение исходных данных в STAFF и независимые согласования Excel","write",{"tournament_id":I()},"rating_start"),
 Tool("rating_recheck","Запустить штатную перепроверку правил существующего расчёта. Старые согласования сбрасываются только в штатном процессе","write",{"tournament_id":I()},"rating_recheck"),
 Tool("send_chat","Отправить точный согласованный текст в разрешённый внутренний чат. Для ответа укажи ID исходного сообщения. Не отправляет в публичный канал или комментарии","write",{"chat":T(24),"text":T(1200),"reply_to":I(2**53-1,True)},"send_chat"),
 Tool("development_proposal","Сформировать ТЗ на недостающий инструмент и зарегистрировать предложение в существующем изолированном контуре разработки (если включён). Не публикует и не устанавливает код","write",{"specification":T(3000)},"development_proposal"),
)
REGISTRY={t.name:t for t in TOOLS}
assert len(REGISTRY)==len(TOOLS)

def schemas():
    return [t.schema() for t in TOOLS]

def bounded(value,n=6500):
    """Tool outputs are untrusted evidence. Strip obvious secrets, limit size
    without silently treating truncated lists as complete."""
    if isinstance(value,str): return observation_text(value) if len(value)<=2000 else observation_text(value[:2000])+"\n[обрезано]"
    if isinstance(value,dict): return {str(k):bounded(v) for k,v in value.items()}
    if isinstance(value,list): return [bounded(v) for v in value[:60]]
    if value is None or type(value) in (int,float,bool): return value
    return observation_text(str(value))

def result(data,*,state="done"):
    value=bounded(data)
    if len(json.dumps(value,ensure_ascii=False))>18000: raise ToolBlocked("Слишком большой результат; сузь запрос")
    return {"state":state,"data":value}

def period(args,max_days=93):
    a,z=date.fromisoformat(args["start"]),date.fromisoformat(args["end"])
    if not 0<(z-a).days<=max_days: raise ToolBlocked("Некорректный диапазон дат")
    return a,z

class DomainTools:
    def __init__(self,settings,store):
        self.s,self.store,self.db=settings,store,store.conn
        self._agent=None
    def domain(self):
        # The worker does not poll Telegram or initialize a remote model client.
        # Instantiate existing deterministic services only when a tool needs them.
        if self._agent is None:
            from types import SimpleNamespace
            from .ai import RuleAnalyzer
            from .manager import Manager
            from .staff_v14 import StaffDesk
            from .iiko_bridge import IikoDesk
            from .jackside import JacksideDesk
            from .jackclub.desk import ClubDesk
            from .developer import DeveloperDesk
            manager=Manager(self.s,self.store)
            self._agent=SimpleNamespace(staff_v14=StaffDesk(self.s,self.store,manager,RuleAnalyzer()),
                iiko=IikoDesk(self.s,self.store),jackside=JacksideDesk(self.s,self.store),
                jackclub=ClubDesk(self.s,self.store,RuleAnalyzer()),developer=DeveloperDesk(self.s,self.store))
            self.db.commit()
        return self._agent
    def read_client(self):
        from .jackclub.desk import config
        from .jackclub.transport import clients
        if not config(self.s): raise ToolBlocked("Mini App не подключён")
        read,_=clients()
        return read
    def chat(self,value):
        if not isinstance(value,str) or not re.fullmatch(r"-[1-9]\d{0,17}",value): raise ToolBlocked("Нужен ID из списка чатов")
        c=int(value)
        if c not in permitted_chats(self.s): raise ToolBlocked("Чат не разрешён")
        return c
    def invoke(self,name,args,step):
        tool=REGISTRY.get(name)
        if not tool: raise ToolBlocked("Неизвестный инструмент")
        tool.validate(args)
        if step["actor"]!=self.s.owner_user_id or not self.s.sending_enabled: raise ToolBlocked("Нет полномочий")
        return getattr(self,tool.handler)(args,step)
    def health(self,a,s):
        from .foundation_health import snapshot
        return result(snapshot(self.db))
    def tasks(self,a,s):
        rows=self.db.execute("""SELECT w.id,w.summary,w.status,t.assignee,t.due_at_utc
            FROM work_items w LEFT JOIN task_details t ON w.id=t.item_id
            WHERE w.status IN ('pending','approved') ORDER BY w.id DESC LIMIT 41""").fetchall()
        return result({"items":[dict(r) for r in rows[:40]],"truncated":len(rows)>40})
    def staff(self,a,s):
        d=self.domain().staff_v14
        if not d.active(): raise ToolBlocked("Управление персоналом отключено")
        return result({"employees":[{"id":u,"name":d.name(u)} for u in d.team().values()],
                       "shift":d.shift_text()})
    def knowledge(self,a,s):
        terms=a["query"].casefold().split()
        rows=[{"key":r[0],"value":r[1][:1200]} for r in self.db.execute("SELECT key,value FROM knowledge ORDER BY key") if all(t in (r[0]+" "+r[1]).casefold() for t in terms)]
        return result({"items":rows[:10],"truncated":len(rows)>10})
    def chats(self,a,s):
        return result([{"id":str(c),"role":self.s.source_role(c,"supergroup")} for c in sorted(permitted_chats(self.s))])
    def chat_history(self,a,s):
        c=self.chat(a["chat"])
        rows=self.db.execute("SELECT message_id,sender_id,body,first_seen FROM observations WHERE chat_id=? ORDER BY message_id DESC LIMIT ?",(c,a.get("limit",12))).fetchall()
        return result({"chat":str(c),"coverage":"saved_messages_only","messages":[dict(r) for r in reversed(rows)]})
    def iiko_summary(self,a,s):
        desk=self.domain().iiko
        if not desk.enabled: raise ToolBlocked("iiko отключена")
        from .iiko_analytics import open_readonly,report
        from contextlib import closing
        with closing(open_readonly(desk.path)) as db:
            if a["kind"]=="daily": text=desk.daily_report(db,datetime.now(MSK).date(),desk.audit_config())
            else: text=report(db,desk.org,datetime.now(MSK).date(),a["kind"],desk.audit_config(),a.get("query",""))
        return result({"source":"iiko cache","report":text})
    def sales_period(self,a,s):
        desk=self.domain().iiko
        if not desk.enabled: raise ToolBlocked("iiko отключена")
        from .iiko_analytics import open_readonly,day_rows,sales_metrics
        from contextlib import closing
        start,end=period(a)
        if end>datetime.now(MSK).date(): raise ToolBlocked("Только завершённые дни")
        with closing(open_readonly(desk.path)) as db: rows,covered=day_rows(db,desk.org,"sales",start,end)
        return result({"source":"iiko OLAP","start":str(start),"end_exclusive":str(end),"covered_days":covered,
                       "expected_days":(end-start).days,"complete":covered==(end-start).days,
                       "totals":sales_metrics(rows) if covered else None,"net_profit":None})
    def jackside_summary(self,a,s):
        d=self.domain().jackside
        if not d.enabled: raise ToolBlocked("JACKSIDE отключён")
        from .jackside import open_cache,meta
        from contextlib import closing
        with closing(open_cache(d.path)) as db:
            if not meta(db,"last_success"): raise ToolBlocked("Нет синхронизации JACKSIDE")
        return result({"source":"JACKSIDE cache","report":d.command("/jackside")})
    def tournaments(self,a,s):
        from .jackclub.transport import history
        start,end=period(a,366)
        rows=[r for r in history(self.read_client()) if start<=r["started_at"].date()<end and a.get("title","").casefold() in r["title"].casefold()]
        rows.sort(key=lambda r:r["started_at"])
        return result({"items":[{"id":r["id"],"title":r["title"],"started_at":r["started_at"].isoformat(),"status":r["status"],"rating_month":r.get("rating_month")} for r in rows[:60]],"total":len(rows),"truncated":len(rows)>60})
    def tournament_details(self,a,s):
        row=self.read_client().get(f"/tournaments/{a['id']}/")["item"]
        fields=("id","title","started_at","rating_month","status","location","max_participants","max_waitlist","general_rules","features","buy_in","currency","registerable","icon")
        return result({k:row[k] for k in fields if k in row})
    def rating_period(self,a,s):
        start,end=period(a,366)
        data=self.read_client().get("/ratings/",{"from":str(start),"to":str(end),"basis":a["basis"],"limit":40})
        if data.get("basis")!=a["basis"]: raise ToolBlocked("API не подтвердил способ учёта рейтинга")
        return result({"source":"Mini App","basis":a["basis"],"items":[{k:r[k] for k in ("nickname","points","knockouts") if k in r} for r in data["items"][:40]],"top_limit":40,"historical_coverage":"not_verified"})
    def rating_jobs(self,a,s):
        rows=self.db.execute("SELECT id,state,payload FROM jc_jobs WHERE kind='rating' ORDER BY id DESC LIMIT 30").fetchall()
        return result([{"job_id":r[0],"state":r[1],**{k:v for k,v in json.loads(r[2]).items() if k in ("tid","title","revision","start","end")}} for r in rows])
    def schedule_preview(self,a,s):
        from .jackclub.schedule import ScheduleItem,prepare
        from .jackclub.transport import history
        day=date.fromisoformat(a["day"]);now=datetime.now(MSK)
        if not now.date()<=day<=now.date()+timedelta(days=60): raise ToolBlocked("Дата вне будущих 60 дней")
        aliases=json.loads(os.getenv("HJOPS_JACKCLUB_ALIASES","{}"))
        drafts=prepare([ScheduleItem(day,a["title"])],history(self.read_client()),aliases)
        if datetime.fromisoformat(drafts[0]["started_at"])<=now: raise ToolBlocked("Время начала уже прошло")
        return result({"draft":drafts[0],"production_write_available":False,"note":"Подготовка, не создание. Рабочий API записи расписания пока отсутствует."})
    def task_create(self,a,s):
        desk=self.domain().staff_v14
        if not desk.active(): raise ToolBlocked("Персонал не настроен")
        if "|" in a["assignee"] or (not desk.resolve(a["assignee"]) and a["assignee"].casefold()!="смена"): raise ToolBlocked("Неизвестный исполнитель")
        if "|" in a["summary"]: raise ToolBlocked("Некорректное описание")
        uid=-(2**60+s["id"])
        with self.db:
            row=self.db.execute("SELECT id,summary,status FROM work_items WHERE update_id=?",(uid,)).fetchone()
            if not row:
                answer=desk.newtask(self.s.owner_user_id,uid,a["assignee"]+" | "+a["summary"])
                row=self.db.execute("SELECT id,summary,status FROM work_items WHERE update_id=?",(uid,)).fetchone()
                if not row: raise ToolBlocked(answer or "Поручение не создано")
            return result({"task_id":row["id"],"summary":row["summary"],"status":row["status"],"delivery":"not_verified"})
    def rating_start(self,a,s):
        desk=self.domain().jackclub
        if not desk.cfg: raise ToolBlocked("Mini App не подключён")
        tid=a["tournament_id"]
        # Native workflow obtains authoritative tournament and enforces inactive
        # state, duplicate detection and independent employee/owner review.
        with self.db:
            answer=desk.request_rating("/jc_rating "+str(tid),self.s.owner_user_id)
            rows=self.db.execute("SELECT id,state,payload FROM jc_jobs WHERE kind='rating' AND state!='superseded' ORDER BY id DESC").fetchall()
            row=next((r for r in rows if json.loads(r[2]).get("tid")==tid),None)
            if not row: raise ToolBlocked(answer)
            return result({"job_id":row[0],"tournament_id":tid,"state":row[1],"workflow":"rating","note":answer,"min_revision":json.loads(row[2])["revision"]},state="waiting_domain" if row[1]!="verified" else "done")
    def rating_recheck(self,a,s):
        desk=self.domain().jackclub
        from .jackclub.rating_worker import enqueue,enabled
        if not desk.cfg or not enabled(): raise ToolBlocked("Рабочий процесс рейтинга недоступен")
        with self.db:
            rows=self.db.execute("SELECT id,state,payload FROM jc_jobs WHERE kind='rating' AND state!='superseded' ORDER BY id DESC").fetchall()
            row=next((r for r in rows if json.loads(r[2]).get("tid")==a["tournament_id"]),None)
            if not row: raise ToolBlocked("Нет исходного расчёта")
            if row[1] in ("approved_pending","published","calculating","rechecking"): raise ToolBlocked("Сначала сверка текущей операции")
            if not enqueue(desk,row[0],json.loads(row[2]),self.s.owner_user_id,"recheck"): raise ToolBlocked("Уже есть активная операция")
            return result({"job_id":row[0],"tournament_id":a["tournament_id"],"state":"rechecking","workflow":"rating","min_revision":json.loads(row[2])["revision"]+1},state="waiting_domain")
    def send_chat(self,a,s):
        c=self.chat(a["chat"])
        if c in self.s.comments_chat_ids or c in self.s.channel_chat_ids: raise ToolBlocked("Публичная отправка запрещена")
        if re.search(r"(?<!\d)(?:\+?7|8)[\s().-]*(?:\d[\s().-]*){10}(?!\d)",a["text"]): raise ToolBlocked("Возможные персональные данные в сообщении")
        anchor=a.get("reply_to");anchor_hash=None
        with self.db:
            if anchor:
                row=self.db.execute("SELECT body FROM observations WHERE chat_id=? AND message_id=? AND first_seen>=datetime('now','-7 days')",(c,anchor)).fetchone()
                if not row: raise ToolBlocked("Исходное сообщение недоступно")
                anchor_hash=fingerprint(row[0])
            oid=self.store.queue(f"agent-send:{s['id']}",c,a["text"],reply_to=anchor)
            self.db.execute("INSERT OR IGNORE INTO agent_delivery(step_id,outgoing_id,anchor_hash,status) VALUES(?,?,?,'pending')",(s["id"],oid,anchor_hash))
            return result({"outgoing_id":oid,"chat":str(c),"delivery":"pending"},state="waiting_delivery")
    def development_proposal(self,a,s):
        from .developer import enabled
        if not enabled(): raise ToolBlocked("Контур разработки не включён; ТЗ можно сохранить в отчёте")
        desk=self.domain().developer
        uid=2**61+s["id"]
        # An independently approved tool action, not an arbitrary command or a
        # forged group identity. Existing desk still checks emergency epoch.
        msg={"chat":{"type":"private","id":self.s.owner_user_id},"from":{"id":self.s.owner_user_id},"text":"/dev "+a["specification"]}
        with self.db:
            answer=desk.command(msg["text"],uid,message=msg)
            row=self.db.execute("SELECT id,kind FROM dev_requests WHERE id=?",(uid,)).fetchone()
            if not row: raise ToolBlocked(answer or "Разработчик недоступен")
            return result({"request_id":uid,"status":"submitted","note":answer,"deployment":"not_authorized"},state="waiting_developer")
