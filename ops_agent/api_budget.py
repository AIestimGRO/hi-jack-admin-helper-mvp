"""Shared per-process reservation ledger, explicit operator-supplied USD rates.

No model input/output is stored. The ledger conservatively reserves before calls.
Unknown usage after timeout remains reserved; no automatic refund on ambiguity.
"""
import json
import logging
import os
import time
from datetime import datetime
from decimal import Decimal, ROUND_CEILING
from contextlib import contextmanager
from contextvars import ContextVar
from zoneinfo import ZoneInfo
from .resilience import connection, guarded

class BudgetExceeded(RuntimeError):
    def __init__(self,message,*,reason=None):
        super().__init__(message)
        self.reason=reason

_mission=ContextVar("jack_mission_budget",default=None)
_request=ContextVar("jack_request_budget",default=None)

@contextmanager
def request_scope(*,owner_private=False):
    """Trusted application entrypoints only; never inferred from user/model text.

    The exception is for model responses to the authenticated owner. Every
    reservation is still counted in the shared daily and monthly ledger.
    """
    state={"owner_private":owner_private is True,"denial":None}
    token=_request.set(state)
    try:yield state
    finally:_request.reset(token)

def _deny(reason,message):
    scope=_request.get()
    if scope is not None:scope["denial"]=reason
    raise BudgetExceeded(message,reason=reason)

def owner_daily_exempt(endpoint):
    scope=_request.get()
    return bool(endpoint=="responses" and scope and scope["owner_private"])

def denial_text(reason,*,owner=False):
    if reason=="daily":
        return ("Дневного бюджета JACK недостаточно для следующего запроса к модели. "
                "До обновления лимита (00:00 МСК) или его увеличения доступны базовые функции, локальные сценарии и расчёты без платной модели.")
    if reason=="monthly":
        return ("Месячного бюджета JACK недостаточно для следующего запроса к модели. "
                "Доступны базовые функции и локальные расчёты без платной модели.")
    if reason=="mission":
        return "Лимит этой миссии не позволяет выполнить ещё один вызов модели. Уже выполненные действия не повторяю."
    return "Платная модель недоступна; подтверждения выполнения нет."

@contextmanager
def mission_scope(key,limit):
    if not isinstance(key,str) or not key or len(key)>128 or type(limit) is not int or limit<=0:
        raise BudgetExceeded("Invalid mission scope")
    token=_mission.set((key,limit))
    try: yield
    finally: _mission.reset(token)

def micro(value):
    d=Decimal(str(value))
    if not d.is_finite() or d<0: raise ValueError("Invalid budget value")
    return int((d*1000000).to_integral_value(rounding=ROUND_CEILING))

def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS api_usage(
      id INTEGER PRIMARY KEY, day TEXT NOT NULL, month TEXT NOT NULL, model TEXT NOT NULL,
      endpoint TEXT NOT NULL, reserved INTEGER NOT NULL, charged INTEGER NOT NULL,
      status TEXT NOT NULL, input_tokens INTEGER, output_tokens INTEGER, created REAL NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS api_usage_day ON api_usage(day)")
    db.execute("CREATE INDEX IF NOT EXISTS api_usage_month ON api_usage(month)")
    db.execute("CREATE TABLE IF NOT EXISTS api_mission_usage(usage_id INTEGER PRIMARY KEY,mission TEXT NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS api_mission_usage_key ON api_mission_usage(mission)")

def rates(model):
    try:
        raw=json.loads(os.environ["HJOPS_API_RATES_JSON"])[model]
        if not isinstance(raw,dict): raise ValueError()
        return raw
    except (KeyError,ValueError,TypeError): raise BudgetExceeded("No verified rate configured for model") from None

def estimate(endpoint,kwargs,rate):
    if endpoint!="responses" or any(x in json.dumps(kwargs.get("input",""),default=str) for x in ('"input_image"','"input_audio"','"input_file"')):
        if "media_reserve_usd" not in rate: raise BudgetExceeded("Media reservation not configured")
        return micro(rate["media_reserve_usd"])
    # UTF-8 bytes + generous fixed protocol/schema margin. No cache discount.
    n=len(json.dumps(kwargs,ensure_ascii=False,default=str).encode())+4096
    m=kwargs.get("max_output_tokens",2048)
    if type(m) is not int or not 1<=m<=120000: raise BudgetExceeded("Invalid output limit")
    return int((Decimal(n)*Decimal(str(rate["input_per_million"]))+Decimal(m)*Decimal(str(rate["output_per_million"]))).to_integral_value(rounding=ROUND_CEILING))

def reserve(model,endpoint,amount):
    if amount<=0: raise BudgetExceeded("Positive API reservation required")
    try:
        daily=micro(os.environ["HJOPS_API_DAILY_USD"])
        monthly=micro(os.environ["HJOPS_API_MONTHLY_USD"])
    except (KeyError,ValueError,ArithmeticError): raise BudgetExceeded("Configure explicit API budgets") from None
    local=datetime.now(ZoneInfo("Europe/Moscow"));day=local.date().isoformat();month=day[:7]
    with connection() as db:
        with db: schema(db)
        db.execute("BEGIN IMMEDIATE")
        d=db.execute("SELECT COALESCE(SUM(charged),0) FROM api_usage WHERE day=?",(day,)).fetchone()[0]
        m=db.execute("SELECT COALESCE(SUM(charged),0) FROM api_usage WHERE month=?",(month,)).fetchone()[0]
        # Monthly ceiling is always enforced, including the owner's chat.
        # Daily use includes all model calls, even exempt owner responses.
        if m+amount>monthly:
            db.rollback();_deny("monthly","API spending limit reached")
        if d+amount>daily and not owner_daily_exempt(endpoint):
            db.rollback();_deny("daily","API spending limit reached")
        i=db.execute("INSERT INTO api_usage(day,month,model,endpoint,reserved,charged,status,created) VALUES(?,?,?,?,?,?,'reserved',?)",(day,month,model,endpoint,amount,amount,time.time())).lastrowid
        scope=_mission.get()
        if scope:
            key,cap=scope
            used=db.execute("SELECT COALESCE(SUM(u.charged),0) FROM api_usage u JOIN api_mission_usage m ON m.usage_id=u.id WHERE m.mission=?",(key,)).fetchone()[0]
            if used+amount>cap:
                db.rollback();_deny("mission","Mission spending limit reached")
            db.execute("INSERT INTO api_mission_usage VALUES(?,?)",(i,key))
        db.commit();return i

def settle(i,response,rate,endpoint):
    usage=getattr(response,"usage",None)
    n=getattr(usage,"input_tokens",None);m=getattr(usage,"output_tokens",None)
    if endpoint!="responses" or type(n) is not int or type(m) is not int or min(n,m)<0: return
    cost=int((Decimal(n)*Decimal(str(rate["input_per_million"]))+Decimal(m)*Decimal(str(rate["output_per_million"]))).to_integral_value(rounding=ROUND_CEILING))
    with connection() as db,db:
        db.execute("UPDATE api_usage SET charged=?,status='settled',input_tokens=?,output_tokens=? WHERE id=? AND status='reserved'",(cost,n,m,i))

def mission_cost(key):
    """Read the actual reservation ledger; distinguish settled estimates from unknown usage."""
    with connection() as db,db:
        schema(db)
        row=db.execute("""SELECT COALESCE(SUM(CASE WHEN u.status='settled' THEN u.charged ELSE 0 END),0),
            COALESCE(SUM(CASE WHEN u.status!='settled' THEN u.charged ELSE 0 END),0)
            FROM api_usage u JOIN api_mission_usage m ON m.usage_id=u.id WHERE m.mission=?""",(key,)).fetchone()
        return int(row[0]),int(row[1])

def report():
    if os.getenv("HJOPS_API_BUDGET_ENABLED")!="true": return "Контроль API: выключен."
    with connection() as db,db:
        schema(db)
        day=datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()
        d=db.execute("SELECT COALESCE(SUM(charged),0),COUNT(*) FROM api_usage WHERE day=?",(day,)).fetchone()
        m=db.execute("SELECT COALESCE(SUM(charged),0),COUNT(*) FROM api_usage WHERE month=?",(day[:7],)).fetchone()
        pending=db.execute("SELECT COUNT(*) FROM api_usage WHERE status='reserved' AND month=?",(day[:7],)).fetchone()[0]
        daily=micro(os.environ["HJOPS_API_DAILY_USD"]);monthly=micro(os.environ["HJOPS_API_MONTHLY_USD"])
        return (f"API (локальная оценка, USD):\nСегодня: {d[0]/1000000:.4f}, вызовов {d[1]}. Дневной лимит: {daily/1000000:.2f}.\n"
                f"Месяц: {m[0]/1000000:.4f}, вызовов {m[1]}. Месячный лимит: {monthly/1000000:.2f}.\n"
                f"Без подтверждённого usage: {pending}. В личке владельца ответы модели не ограничены дневным лимитом; месячный и лимит миссии сохраняются. Все расходы учитываются.")

def risk_summary():
    messages=[]
    try:
        if os.getenv("HJOPS_CIRCUIT_BREAKER_ENABLED")=="true":
            with connection() as db:
                names=[r[0] for r in db.execute("SELECT service FROM circuit_state WHERE until>? ORDER BY service",(time.time(),))]
                if names: messages.append("Circuit Breaker ограничивает вызовы: "+", ".join(names))
        if os.getenv("HJOPS_API_BUDGET_ENABLED")=="true":
            day=datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()
            with connection() as db,db:
                schema(db)
                for col,label,key,value in (("day","дневной","HJOPS_API_DAILY_USD",day),("month","месячный","HJOPS_API_MONTHLY_USD",day[:7])):
                    cap=micro(os.environ[key])
                    used=db.execute(f"SELECT COALESCE(SUM(charged),0) FROM api_usage WHERE {col}=?",(value,)).fetchone()[0]
                    if cap==0 or used>=cap*0.8:
                        messages.append(f"API: {label} бюджет — {used/1000000:.4f}/{cap/1000000:.4f} USD (локальная оценка).")
    except Exception: messages.append("Не удалось проверить журнал лимитов и Circuit Breaker.")
    return messages

class Endpoint:
    def __init__(self,raw,name): self.raw,self.name=raw,name
    def create(self,*args,**kwargs):
        def call():
            if os.getenv("HJOPS_API_BUDGET_ENABLED")!="true":
                if _mission.get(): raise BudgetExceeded("Mission requires API budget")
                return self.raw.create(*args,**kwargs)
            if args or kwargs.get("stream") or kwargs.get("background"): raise BudgetExceeded("Unsupported unmetered request")
            if self.name=="responses": kwargs.setdefault("max_output_tokens",2048)
            model=kwargs.get("model")
            rate=rates(model)
            try:
                for k in ("input_per_million","output_per_million"):
                    if not Decimal(str(rate[k])).is_finite() or Decimal(str(rate[k]))<0: raise ValueError()
            except (KeyError,ValueError,TypeError,ArithmeticError): raise BudgetExceeded("Invalid configured rate") from None
            i=reserve(model,self.name,estimate(self.name,kwargs,rate))
            result=self.raw.create(**kwargs)
            try: settle(i,result,rate,self.name)
            except Exception: logging.warning("API usage settlement failed; reservation retained")
            return result
        return guarded("openai",call)
    def __getattr__(self,name): return getattr(self.raw,name)

class Client:
    def __init__(self,raw): self.raw=raw
    @property
    def responses(self): return Endpoint(self.raw.responses,"responses")
    @property
    def audio(self):
        from types import SimpleNamespace
        return SimpleNamespace(transcriptions=Endpoint(self.raw.audio.transcriptions,"transcription"))
    def with_options(self,**kwargs):
        if os.getenv("HJOPS_API_BUDGET_ENABLED")=="true": kwargs["max_retries"]=0
        return Client(self.raw.with_options(**kwargs))
    def __getattr__(self,name): return getattr(self.raw,name)

def wrap(raw):
    if os.getenv("HJOPS_API_BUDGET_ENABLED")=="true" or os.getenv("HJOPS_CIRCUIT_BREAKER_ENABLED")=="true":
        if os.getenv("HJOPS_API_BUDGET_ENABLED")=="true": raw=raw.with_options(max_retries=0)
        return Client(raw)
    return raw
