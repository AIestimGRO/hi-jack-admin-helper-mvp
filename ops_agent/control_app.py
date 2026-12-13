"""JACK CONTROL: owner-only Telegram Mini App adapter.

Uses existing JACK mission/approval and read tools. No independent business
write paths. A deployment requires an explicit HTTPS reverse proxy and
owner-specific Telegram menu registration. Preview must not use production data.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qsl
from wsgiref.simple_server import make_server

from .core import Settings, Store
from . import agent_models as models, agent_workflows as workflows, owner_capabilities as cap
from .agent_runtime import MissionDesk, BUTTON, TERMINAL
from .agent_tools import DomainTools, REGISTRY, ToolBlocked, safe_text
from .iiko import MSK

LOG = logging.getLogger(__name__)
ASSETS = Path(__file__).with_name("control_web")
MAX_AGE = 3600
MAX_BODY = 16384
REQUEST_ID = re.compile(r"[a-zA-Z0-9_-]{16,80}\Z")
SECTIONS = frozenset({"home","missions","tasks","staff","tournaments","rating","stock",
                      "supply","reports","finance","jackside","health","knowledge","stream"})

class Rejected(Exception):
    def __init__(self,status,message):
        super().__init__(message)
        self.status=status

def authenticate(init_data, token, owner, *, now=None):
    """Verify signed Telegram initData; never trust initDataUnsafe."""
    if not isinstance(init_data,str) or not 1<=len(init_data)<=8192 or not token:
        raise Rejected(401,"Открой JACK CONTROL из Telegram.")
    try:
        pairs=parse_qsl(init_data,keep_blank_values=True,strict_parsing=True,max_num_fields=40)
        values=dict(pairs)
        if len(pairs)!=len(values):
            raise ValueError("duplicate")
        received=values.pop("hash")
        check="\n".join(f"{key}={value}" for key,value in sorted(values.items()))
        secret=hmac.digest(b"WebAppData",token.encode(),"sha256")
        expected=hmac.new(secret,check.encode(),hashlib.sha256).hexdigest()
        if not hmac.compare_digest(received,expected):
            raise ValueError("invalid signature")
        stamp=int(values["auth_date"])
        age=(time.time() if now is None else now)-stamp
        if not -30<=age<=MAX_AGE:
            raise ValueError("expired")
        user=json.loads(values["user"])
        if type(user["id"]) is not int:
            raise ValueError("invalid user")
    except (ValueError,TypeError,KeyError,UnicodeError):
        raise Rejected(401,"Сессия недействительна. Закрой и открой приложение.") from None
    if user["id"]!=owner:
        raise Rejected(403,"Доступ только владельцу клуба.")
    return user["id"]

def request_key(value,namespace):
    if not isinstance(value,str) or not REQUEST_ID.fullmatch(value):
        raise Rejected(400,"Некорректный идентификатор запроса.")
    # Separate from normal Telegram update IDs. Keep 64-bit IDs as strings in JS.
    digest=hashlib.sha256(("jack-control:"+namespace+":"+value).encode()).digest()
    return (1<<61)|(int.from_bytes(digest[:8],"big")&((1<<61)-1))

def number_id(value):
    if not isinstance(value,str) or not re.fullmatch(r"[1-9]\d{0,18}",value):
        raise Rejected(400,"Некорректный ID.")
    n=int(value)
    if n>=2**63:
        raise Rejected(400,"Некорректный ID.")
    return n

def json_default(value):
    if isinstance(value,Decimal):
        return str(value)
    if isinstance(value,datetime):
        return value.isoformat()
    raise TypeError("Unsupported data type")

class Control:
    def __init__(self,settings,store):
        self.s,self.store,self.db=settings,store,store.conn
        self.desk=MissionDesk(settings,store)
        self.tools=DomainTools(settings,store)
        self.db.commit()

    def read_tool(self,name,args):
        if name not in REGISTRY or REGISTRY[name].effect!="read":
            raise Rejected(403,"Инструмент недоступен.")
        return self.tools.invoke(name,args,{"actor":self.s.owner_user_id})["data"]

    def mission_list(self,limit=60):
        rows=self.db.execute("""SELECT * FROM agent_missions WHERE actor=?
            ORDER BY CASE WHEN status IN ('wait_model','wait_question','wait_approval') THEN 0
            WHEN status IN ('answered','verified','blocked','uncertain','cancelled','expired') THEN 2
            ELSE 1 END,updated DESC LIMIT ?""",(self.s.owner_user_id,limit))
        items=[]
        for m in rows:
            item={k:m[k] for k in ("goal","status","tier","created","updated","final","revision","calls")}
            item["id"]=str(m["id"])
            if m["status"] in ("wait_model","wait_question","wait_approval"):
                receipt=self.desk.delivered(m)
                if receipt:
                    buttons=[]
                    try:
                        markup=json.loads(receipt["reply_markup_json"] or "{}")
                        for line in markup.get("inline_keyboard",[]):
                            for b in line:
                                data=b.get("callback_data","")
                                match=BUTTON.fullmatch(data)
                                if match and int(match[2])==m["id"] and int(match[3])==m["revision"]:
                                    buttons.append({"label":b["text"],"action":data})
                    except (ValueError,TypeError,KeyError):
                        buttons=[]
                    item["prompt"]={"text":receipt["text"],"binding":m["prompt_hash"],
                                    "revision":m["revision"],"buttons":buttons}
                else:
                    item["prompt_unavailable"]=True
            items.append(item)
        return items

    def stock(self):
        from .iiko_analytics import open_readonly,latest
        from .supply_stock import consolidated_stock
        d=self.tools.domain().iiko
        if not d.enabled:
            raise ToolBlocked("iiko отключена")
        with closing(open_readonly(d.path)) as db:
            cat,ct,_=latest(db,d.org,"catalog")
            stock,st,_=latest(db,d.org,"stock")
            if not ct or not st:
                raise ToolBlocked("Нет снимка iiko")
            rows=consolidated_stock(cat,stock,d.org,d.audit_config(),stock_at=st,now=datetime.now(timezone.utc))
            from .control_stock import organize_stock
            rows,hidden=organize_stock(rows,cat)
            units={u["id"]:u.get("name","") for u in cat.get("units",[])}
            for row in rows:
                row["unit"]=units.get(row["unit_id"],"")
            return {"items":rows,"hidden":hidden,"stock_at":st,"catalog_at":ct,"coverage":"consolidated accounting estimate; not physical count"}

    def reports(self):
        # Only private owner reports already generated/delivered by JACK.
        prefixes=("iiko-report:%","iiko-negative-private:%","daily-digest:%","jc:doc:%",
                  "iiko-deleted:%","iiko-writeoff:%","deleted-writeoff:%")
        where=" OR ".join("event_key LIKE ?" for _ in prefixes)
        rows=self.db.execute("SELECT id,event_key,text,sent_at,sent_message_id FROM outgoing "
            "WHERE target_chat_id=? AND sent_at IS NOT NULL AND ("+where+") ORDER BY id DESC LIMIT 50",
            (self.s.owner_user_id,*prefixes))
        return {"items":[dict(r) for r in rows],"coverage":"latest delivered owner report messages; documents remain in Telegram"}

    def optional_read(self, name, args):
        try:
            return self.read_tool(name,args)
        except Exception as exc:
            LOG.warning("Optional dashboard source %s: %s",name,type(exc).__name__)
            return None

    def native_questions(self):
        from .control_tasks import list_tasks
        cards=list_tasks(self)
        tasks=[{**c,"kind":c.get("attention") or c["kind"],"action":"task_review" if c["status"]=="pending" else "telegram_only"}
               for c in cards if c["bucket"]=="proposals" or c.get("attention")]
        review_count=sum(c["bucket"]=="review" for c in cards)
        signal_count=sum(c["bucket"]=="signals" for c in cards)
        ratings=self.optional_read("rating_jobs",{})
        # Only known local blocked / table-selection statuses; no claim that
        # a historical superseded rating is currently awaiting publication.
        recent={}
        for r in ratings or []:
            if r.get("tid") is not None: recent.setdefault(str(r["tid"]),r)
        rating_items=[{"id":str(r["job_id"]),"title":r.get("title") or "Турнир #"+str(r["tid"]),
                       "kind":"Рейтинг: требуется проверка" if r["state"]=="blocked" else "Рейтинг: число столов",
                       "section":"rating","action":"telegram_only","question_binding":r["fingerprint"]}
                      for r in recent.values() if r.get("state") in ("blocked","tables")]
        return tasks+rating_items, {"rating_source_available":ratings is not None, "review_count":review_count, "signal_count":signal_count}

    def decisions(self):
        from .control_questions import split_questions
        missions=self.mission_list()
        cards,meta=self.native_questions()
        active,archived=split_questions(self,cards)
        count=self.db.execute("SELECT COUNT(*) FROM agent_missions WHERE actor=? AND status IN ('wait_model','wait_question','wait_approval')",(self.s.owner_user_id,)).fetchone()[0]
        return {"items":missions,"native":active,"resolved_questions":archived,"waiting_count":count,
                "native_count":len(active),"resolved_count":len(archived),**meta,
                "native_actions":"Вопрос можно закрыть здесь без изменения рейтинга или поручения."}

    def dashboard(self,today):
        from .control_tasks import list_tasks
        cards=list_tasks(self)
        tasks={"pending":sum(c["bucket"]=="proposals" for c in cards),"approved":sum(c["bucket"]=="active" for c in cards)}
        decisions=self.decisions()
        missions=decisions["items"]
        waiting=[m for m in missions if m["status"] in ("wait_model","wait_question","wait_approval")]
        sales=self.optional_read("sales_period",{"start":str(today-timedelta(days=1)),"end":str(today)})
        week=self.optional_read("sales_period",{"start":str(today-timedelta(days=8)),"end":str(today-timedelta(days=7))})
        tournaments=self.optional_read("tournaments",{"start":str(today),"end":str(today+timedelta(days=8))})
        staff=self.optional_read("staff",{})
        try:
            st=self.stock()
            issues=[{"name":r["name"],"quantity":r["estimated_quantity"],"unit":r["unit"],"reason":"; ".join(r["reasons"])} for r in st["items"] if r["reasons"]]
            stock={"issues":issues,"stock_at":st["stock_at"],"count":len(st["items"])}
        except Exception as exc:
            LOG.warning("Dashboard stock: %s",type(exc).__name__)
            stock=None
        today_events=[r for r in (tournaments or {}).get("items",[]) if r["started_at"][:10]==str(today)]
        reports=self.reports()["items"]
        return {"date":str(today),"tasks":dict(tasks),"waiting":waiting[:6],"missions":missions[:8],
                "sales":sales,"comparison":week,"tournaments_today":today_events if tournaments is not None else None,
                "next_tournaments":(tournaments or {}).get("items",[])[:5],"staff":staff,"stock":stock,
                "native":decisions["native"],"waiting_count":decisions["waiting_count"],
                "native_count":decisions["native_count"],"review_count":decisions["review_count"],"signal_count":decisions["signal_count"],"recent_reports":reports[:3],
                "coverage":"Выручка только за закрытый день; явка по сообщениям; календарь Mini App."}

    def supply(self,today):
        from .iiko_analytics import open_readonly,latest,day_rows
        from .control_supply import plan_supply
        d=self.tools.domain().iiko
        if not d.enabled:raise ToolBlocked("iiko отключена")
        policy=d.audit_config().get("supply_policy",{})
        stock=self.stock()
        with closing(open_readonly(d.path)) as db:
            catalog,_,_=latest(db,d.org,"catalog")
            directory,_,_=latest(db,d.org,"directory")
            catalog["suppliers"]=directory.get("suppliers",[])
            sales,c90=day_rows(db,d.org,"sales",today-timedelta(days=90),today)
            _,c30=day_rows(db,d.org,"sales",today-timedelta(days=30),today)
            _,c7=day_rows(db,d.org,"sales",today-timedelta(days=7),today)
            invoices,_=day_rows(db,d.org,"invoices",today-timedelta(days=90),today)
        calendar=self.optional_read("tournaments",{"start":str(today-timedelta(days=30)),"end":str(today+timedelta(days=15))})
        past=future=None
        if calendar is not None and not calendar.get("truncated"):
            dates=[(datetime.fromisoformat(x["started_at"]).astimezone(MSK).date(),str(x["status"]).upper()) for x in calendar.get("items",[])]
            past={day for day,status in dates if day<today and status=="INACTIVE"}
            future={day for day,status in dates if day>=today and status=="ACTIVE"}
        result=plan_supply(stock,catalog,sales,invoices,policy,today,{7:c7,30:c30,90:c90},past,future)
        return {**result,"suppliers":policy.get("suppliers",{}),"supply_policy":policy,"mode":"planning_only",
                "stock_at":stock["stock_at"],"catalog_at":stock["catalog_at"],
                "stock_coverage":stock["coverage"],"off_ledger_items":policy.get("off_ledger_items",{}),
                "notice":"Расчетные черновики, не заказы. Цена и упаковка требуют проверки. Фактическое наличие подтверждает сотрудник."}

    def section(self,section,params):
        if section not in SECTIONS:
            raise Rejected(404,"Раздел не найден.")
        today=datetime.now(MSK).date()
        if section=="home":
            return self.dashboard(today)
        if section=="missions":
            return self.decisions()
        if section=="tasks":
            from .control_tasks import list_tasks
            cards=list_tasks(self)
            return {"items":cards,"counts":{k:sum(c["bucket"]==k for c in cards) for k in ("active","proposals","signals","review")}}
        if section in ("staff","jackside","health"):
            return self.read_tool({"health":"health","jackside":"jackside_summary"}.get(section,section),{})
        if section=="tournaments":
            return self.read_tool("tournaments",{"start":str(today-timedelta(days=7)),"end":str(today+timedelta(days=61))})
        if section=="rating":
            return self.read_tool("rating_jobs",{})
        if section=="stock":
            return self.stock()
        if section=="supply":
            return self.supply(today)
        if section=="reports":
            return self.reports()
        if section=="finance":
            return self.read_tool("iiko_summary",{"kind":"finance"})
        if section=="knowledge":
            q=params.get("query","")
            if not isinstance(q,str) or len(q)>150:
                raise Rejected(400,"Некорректный поиск.")
            terms=q.casefold().split()
            rows=[{"key":r[0],"value":r[1][:1200]} for r in self.db.execute("SELECT key,value FROM knowledge ORDER BY key") if all(t in (r[0]+" "+r[1]).casefold() for t in terms)]
            return {"items":rows[:60],"truncated":len(rows)>60}
        if section=="stream":
            return {"status":"not_connected","notice":"Трансляции: будущий модуль. Управление OBS, RTMP и камерами не подключено."}
        raise Rejected(404,"Раздел не найден.")

    def create_mission(self,payload):
        goal=payload.get("goal")
        if not isinstance(goal,str) or not safe_text(goal.strip(),2400) or not goal.strip():
            raise Rejected(400,"Введите поручение до 2400 символов, без секретов.")
        if not (models.enabled() and cap.enabled() and self.s.ai_enabled and self.s.sending_enabled):
            raise Rejected(503,"Агент сейчас недоступен.")
        ident=request_key(payload.get("request_id"),"mission")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            existing=self.desk.row(ident)
            if existing:
                if existing["actor"]!=self.s.owner_user_id or existing["goal"]!=goal.strip():
                    raise Rejected(409,"Этот запрос уже использован.")
                return {"id":str(ident),"status":existing["status"]}
            if not self.store.record_update(ident):
                raise Rejected(409,"Этот запрос уже обработан.")
            local=workflows.resolve_workflow(goal.strip()) if workflows.enabled() else None
            self.desk.admit(ident,goal.strip(),local=local)
            row=self.desk.row(ident)
            if not row:
                raise Rejected(409,"Миссия не принята. Проверь доступность агента и активные поручения.")
            return {"id":str(ident),"status":row["status"]}

    def decide(self,payload):
        ident=number_id(payload.get("id"))
        action=payload.get("action")
        binding=payload.get("binding")
        rev=payload.get("revision")
        if not isinstance(action,str) or not isinstance(binding,str) or type(rev) is not int:
            raise Rejected(400,"Некорректное решение.")
        match=BUTTON.fullmatch(action)
        if not match or int(match[2])!=ident or int(match[3])!=rev:
            raise Rejected(400,"Действие не соответствует карточке.")
        if not (models.enabled() and cap.enabled() and self.s.sending_enabled):
            raise Rejected(503,"Агент сейчас недоступен.")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            m=self.desk.row(ident)
            if not m or m["actor"]!=self.s.owner_user_id or m["revision"]!=rev or m["prompt_hash"]!=binding:
                raise Rejected(409,"Карточка устарела. Обнови данные.")
            receipt=self.desk.delivered(m)
            if not receipt:
                raise Rejected(409,"Карточка не доставлена или истекла.")
            try:
                keyboard=json.loads(receipt["reply_markup_json"])["inline_keyboard"]
                allowed=[b.get("callback_data") for line in keyboard for b in line]
            except (ValueError,KeyError,TypeError):
                allowed=[]
            if action not in allowed or not self.desk.decide(m,match[1]):
                raise Rejected(409,"Решение больше не действует. Ничего не выполнено.")
            return {"id":str(ident),"status":self.desk.row(ident)["status"]}

    def answer(self,payload):
        ident=number_id(payload.get("id"))
        answer=payload.get("answer")
        rev=payload.get("revision")
        binding=payload.get("binding")
        if not isinstance(answer,str) or not safe_text(answer.strip(),2400) or type(rev) is not int or not isinstance(binding,str):
            raise Rejected(400,"Некорректный ответ.")
        if not (models.enabled() and cap.enabled() and self.s.sending_enabled):
            raise Rejected(503,"Агент сейчас недоступен.")
        update=request_key(payload.get("request_id"),"answer")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            m=self.desk.row(ident)
            if not m or m["actor"]!=self.s.owner_user_id or m["status"]!="wait_question" or m["revision"]!=rev or m["prompt_hash"]!=binding:
                raise Rejected(409,"Вопрос устарел. Обнови данные.")
            receipt=self.desk.delivered(m)
            if not receipt:
                raise Rejected(409,"Вопрос не доставлен или истёк.")
            # This adapter represents an authenticated Mini App owner reply to
            # the real delivered prompt, not a forged Telegram polling update.
            owner=self.s.owner_user_id
            context={"chat":{"type":"private","id":owner},"from":{"id":owner},
                     "reply_to_message":{"message_id":receipt["sent_message_id"]}}
            if not self.desk.followup(update,answer.strip(),context):
                raise Rejected(409,"Ответ не принят. Открой исходную карточку.")
            return {"id":str(ident),"status":self.desk.row(ident)["status"]}

    def refresh_stock(self,payload):
        from .iiko_scheduler import request_refresh
        import sqlite3
        d=self.tools.domain().iiko
        if not d.enabled or not d.path.is_file():
            raise Rejected(503,"iiko недоступна.")
        key="control-"+str(request_key(payload.get("request_id"),"stock"))
        with closing(sqlite3.connect(d.path,timeout=10)) as db:
            created=request_refresh(db,d.org,key)
            row=db.execute("SELECT request_id,status,requested_at,finished_at FROM iiko_manual_refresh WHERE organization_id=? AND (request_id=? OR status='pending') ORDER BY requested_at DESC LIMIT 1",(d.org,key)).fetchone()
        return {"accepted":created,"status":row[1] if row else "unknown","requested_at":row[2] if row else None}

def make_app(settings,token,origin):
    if not token or not origin.startswith("https://") or origin.endswith("/"):
        raise ValueError("Explicit HTTPS origin and bot token required")
    if not settings.database_path.is_file():
        raise ValueError("Existing OPS database required")
    def app(env,start_response):
        path=env.get("PATH_INFO","")
        method=env.get("REQUEST_METHOD","")
        headers=[("Cache-Control","no-store"),("X-Content-Type-Options","nosniff"),
                 ("Referrer-Policy","no-referrer"),
                 ("Permissions-Policy","camera=(), microphone=(), geolocation=()"),
                 ("Content-Security-Policy","default-src 'none'; script-src 'self' https://telegram.org; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'self' https://web.telegram.org https://*.telegram.org; base-uri 'none'; form-action 'none'")]
        def reply(code,value,ctype="application/json; charset=utf-8"):
            raw=value if isinstance(value,bytes) else json.dumps(value,ensure_ascii=False,default=json_default,allow_nan=False).encode()
            status={200:"OK",400:"Bad Request",401:"Unauthorized",403:"Forbidden",404:"Not Found",405:"Method Not Allowed",409:"Conflict",413:"Payload Too Large",500:"Internal Server Error",503:"Service Unavailable"}[code]
            start_response(f"{code} {status}",headers+[("Content-Type",ctype),("Content-Length",str(len(raw)))])
            return [raw]
        try:
            if method=="GET" and path in ("/","/index.html","/app.css","/app.js"):
                filename="index.html" if path in ("/","/index.html") else path[1:]
                ctype={"index.html":"text/html; charset=utf-8","app.css":"text/css; charset=utf-8","app.js":"text/javascript; charset=utf-8"}[filename]
                return reply(200,(ASSETS/filename).read_bytes(),ctype)
            if not path.startswith("/api/"):
                return reply(404,{"error":"Раздел не найден."})
            if method!="POST":
                return reply(405,{"error":"Недопустимый метод."})
            if env.get("HTTP_ORIGIN")!=origin:
                raise Rejected(403,"Недопустимый источник запроса.")
            auth=env.get("HTTP_AUTHORIZATION","")
            if not auth.startswith("tma "):
                raise Rejected(401,"Открой приложение из Telegram.")
            authenticate(auth[4:],token,settings.owner_user_id)
            if not env.get("CONTENT_TYPE","").split(";")[0]=="application/json":
                raise Rejected(400,"Нужен JSON.")
            try:
                n=int(env.get("CONTENT_LENGTH") or "0")
            except ValueError:
                raise Rejected(400,"Некорректный запрос.") from None
            if not 0<n<=MAX_BODY:
                raise Rejected(413,"Запрос слишком большой.")
            try:
                payload=json.loads(env["wsgi.input"].read(n))
            except (ValueError,UnicodeError):
                raise Rejected(400,"Некорректный JSON.") from None
            if not isinstance(payload,dict):
                raise Rejected(400,"Некорректный запрос.")
            store=Store(settings.database_path)
            try:
                c=Control(settings,store)
                if path=="/api/view":
                    value=c.section(payload.get("section"),payload)
                elif path=="/api/mission":
                    value=c.create_mission(payload)
                elif path=="/api/decision":
                    value=c.decide(payload)
                elif path=="/api/task-decision":
                    from .control_tasks import decide_task
                    value=decide_task(c,payload)
                elif path=="/api/question-decision":
                    from .control_questions import decide_question
                    value=decide_question(c,payload)
                elif path=="/api/answer":
                    value=c.answer(payload)
                elif path=="/api/refresh-stock":
                    value=c.refresh_stock(payload)
                else:
                    raise Rejected(404,"Раздел не найден.")
                return reply(200,{"ok":True,"data":value})
            finally:
                store.conn.close()
        except Rejected as exc:
            return reply(exc.status,{"error":str(exc)})
        except ToolBlocked as exc:
            return reply(409,{"error":str(exc)})
        except Exception as exc:
            LOG.warning("Control request failed: %s",type(exc).__name__)
            return reply(503,{"error":"Данные пока недоступны. Попробуй обновить."})
    return app

def production_app():
    """Opt-in WSGI factory; never binds a public listening socket."""
    if os.getenv("HJOPS_CONTROL_ENABLED")!="true":
        raise RuntimeError("JACK CONTROL is disabled")
    settings=Settings.from_env()
    return make_app(settings,os.environ.get("HJOPS_TELEGRAM_BOT_TOKEN",""),os.environ.get("HJOPS_CONTROL_ORIGIN",""))

def main():
    app=production_app()
    port=int(os.environ.get("HJOPS_CONTROL_PORT","8769"))
    if not 1024<=port<=65535:
        raise ValueError("Invalid port")
    with make_server("127.0.0.1",port,app) as server:
        server.serve_forever()

if __name__=="__main__":
    main()
