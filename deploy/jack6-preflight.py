#!/usr/bin/env python3
"""Read-only VPS inventory. No credential output, inference, database writes,
Telegram messages, restarts or installation."""
import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo
from pathlib import Path
from contextlib import closing
from urllib.parse import urlsplit
from urllib.request import Request,build_opener,HTTPRedirectHandler,ProxyHandler
from urllib.error import HTTPError

APP=Path("/opt/hi-jack-ops-agent-test")
SERVICE="hi-jack-ops-agent-test.service"
AGENT_SERVICE="hjops-agent-worker.service"
TIERS=("fast","standard","reasoning","deep","engineering")
EFFORTS={"","minimal","low","medium","high","xhigh","none"}
FLAG_KEYS=("HJOPS_AI_ENABLED","HJOPS_SENDING_ENABLED","HJOPS_OWNER_CONTROL_V2_ENABLED","HJOPS_OWNER_CONTROL_ENABLED",
    "HJOPS_RATING_WORKER_ENABLED","HJOPS_STAFF_COMPACT_ENABLED","HJOPS_DEVELOPER_ENABLED",
    "HJOPS_API_BUDGET_ENABLED","HJOPS_AGENT_ENABLED","HJOPS_AGENT_WRITE_ENABLED","HJOPS_AGENT_AUTO_REASONING",
    "HJOPS_AGENT_REVIEW_ENABLED","HJOPS_AGENT_LOCAL_WRITE_ENABLED","HJOPS_AGENT_DETERMINISTIC_ENABLED",
    "HJOPS_AGENT_SCHEDULE_WRITE_ENABLED","HJOPS_FILES_ENABLED","HJOPS_IIKO_ENABLED","HJOPS_JACKCLUB_ENABLED",
    "HJOPS_JACKCLUB_READ_ENABLED","HJOPS_JACKCLUB_RATING_WRITE_ENABLED","HJOPS_JACKCLUB_STAGE_WRITE_ENABLED",
    "HJOPS_AGENT_SCHEDULE_WRITE_ENABLED","HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED")
UNITS=(SERVICE,"hjops-owner-worker.service","hjops-rating-worker.service","hjops-agent-worker.service",
       "hi-jack-ops-developer.service","hi-jack-ops-developer.timer","hi-jack-ops-dev-installer.service",
       "hi-jack-ops-dev-installer.timer","hi-jack-ops-updater.service","hi-jack-ops-updater.timer")
MODEL=re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,119}")

def run(*args,timeout=10):
    p=subprocess.run(args,text=True,capture_output=True,timeout=timeout,check=False)
    if p.returncode:raise RuntimeError("local command failed: "+Path(args[0]).name)
    return p.stdout.strip()

def unit(name):
    fields=("LoadState","ActiveState","SubState","MainPID","User","FragmentPath","WorkingDirectory")
    p=subprocess.run(["systemctl","show",name,*[f"-p{x}" for x in fields]],text=True,capture_output=True,timeout=10,check=False)
    return {k:v for line in p.stdout.splitlines() if "=" in line for k,v in [line.split("=",1)] if k in fields}

def env_for(pid):
    if not str(pid).isdigit() or int(pid)<=1:return {}
    raw=Path(f"/proc/{pid}/environ").read_bytes()
    return dict(item.decode("utf-8").split("=",1) for item in raw.split(b"\0") if b"=" in item)

def database_info(env):
    raw=env.get("HJOPS_DATABASE_PATH")
    if not raw:return {"status":"missing explicit path"}
    p=Path(raw).resolve()
    if not p.is_file():return {"status":"missing database","path":str(p)}
    with closing(sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        tables={x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        result={"status":"readable","path":str(p),"size_bytes":p.stat().st_size,"tables":len(tables),"queue_counts":{}}
        for name,column in (("jc_jobs","state"),("jc_rating_work","status"),("owner_cross_jobs","status"),("agent_missions","status"),("agent_steps","state")):
            if name in tables:
                result["queue_counts"][name]={str(a):b for a,b in db.execute(f"SELECT {column},COUNT(*) FROM {name} GROUP BY {column}")}
        return result

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

def safe_flags(env):
    return {k:env.get(k,"unset") if env.get(k,"unset") in ("true","false","unset") else "other"
            for k in FLAG_KEYS}

def agent_configuration(env):
    """Validate the effective Agent Core profile/rate/budget settings without exposing secrets."""
    if env.get("HJOPS_API_BUDGET_ENABLED")!="true":
        return {"status":"disabled","reason":"api_budget_disabled"}
    try:
        profiles=json.loads(env["HJOPS_AGENT_MODELS_JSON"])
        rates=json.loads(env["HJOPS_API_RATES_JSON"])
        if (not isinstance(profiles,dict) or not isinstance(rates,dict)
                or not {"fast","standard"}<=set(profiles) or not set(profiles)<=set(TIERS)):
            raise ValueError
        checked={}
        for tier,value in profiles.items():
            if not isinstance(value,dict) or set(value)!={"model","effort","max_output"}:
                raise ValueError
            model,effort,maximum=value["model"],value["effort"],value["max_output"]
            if (not isinstance(model,str) or not MODEL.fullmatch(model) or effort not in EFFORTS
                    or type(maximum) is not int or not 256<=maximum<=16000):
                raise ValueError
            rate=rates.get(model)
            if not isinstance(rate,dict):raise ValueError
            prices={}
            for key in ("input_per_million","output_per_million"):
                amount=Decimal(str(rate[key]))
                if not amount.is_finite() or amount<0:raise ValueError
                prices[key]=format(amount,"f")
            if "media_reserve_usd" in rate:
                amount=Decimal(str(rate["media_reserve_usd"]))
                if not amount.is_finite() or amount<0:raise ValueError
                prices["media_reserve_usd"]=format(amount,"f")
            checked[tier]={"model":model,"effort":effort or "default",
                           "max_output":maximum,"usd_per_million":prices}
        mission=Decimal(env["HJOPS_AGENT_MISSION_USD"])
        daily=Decimal(env["HJOPS_API_DAILY_USD"])
        monthly=Decimal(env["HJOPS_API_MONTHLY_USD"])
        if (not mission.is_finite() or not 0<mission<=1000
                or not daily.is_finite() or daily<0
                or not monthly.is_finite() or monthly<0):
            raise ValueError
        return {"status":"valid","profiles":checked,"budget":{
            "enabled":True,"mission_usd":format(mission,"f"),
            "daily_usd":format(daily,"f"),"monthly_usd":format(monthly,"f")}}
    except (KeyError,ValueError,TypeError,ArithmeticError):
        return {"status":"invalid","reason":"missing_or_invalid_profile_rate_or_budget"}

def foundation_database_info(env,now=None):
    """Read the separate foundation/API ledger without exposing mission keys or writing SQLite."""
    raw=env.get("HJOPS_FOUNDATION_DB")
    if not raw:
        base=env.get("HJOPS_DATABASE_PATH")
        if not base:return {"status":"missing explicit path"}
        raw=str(Path(base).with_name("foundation.sqlite"))
    p=Path(raw).resolve()
    if not p.is_file():return {"status":"missing database","path":str(p)}
    with closing(sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        tables={x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        result={"status":"readable","path":str(p),"tables":len(tables)}
        if "api_usage" not in tables:
            result["api_usage"]={"status":"ledger table missing"}
            return result
        zone=ZoneInfo("Europe/Moscow")
        local=(now or datetime.now(zone))
        if local.tzinfo is not None:local=local.astimezone(zone)
        day=local.date().isoformat();month=day[:7]
        def summary(column,value):
            row=db.execute("""SELECT
                COALESCE(SUM(CASE WHEN status='settled' THEN charged ELSE 0 END),0),
                COALESCE(SUM(CASE WHEN status!='settled' THEN charged ELSE 0 END),0),
                COUNT(*),COALESCE(SUM(CASE WHEN status!='settled' THEN 1 ELSE 0 END),0)
                FROM api_usage WHERE """+column+"=?",(value,)).fetchone()
            return {"settled_usd":f"{int(row[0] or 0)/1000000:.6f}",
                    "unsettled_reserved_usd":f"{int(row[1] or 0)/1000000:.6f}",
                    "calls":int(row[2] or 0),"unsettled_calls":int(row[3] or 0)}
        by_model=[]
        for row in db.execute("""SELECT model,endpoint,COUNT(*),
            COALESCE(SUM(CASE WHEN status='settled' THEN charged ELSE 0 END),0),
            COALESCE(SUM(CASE WHEN status!='settled' THEN charged ELSE 0 END),0)
            FROM api_usage WHERE month=? GROUP BY model,endpoint ORDER BY model,endpoint""",(month,)):
            by_model.append({"model":row[0],"endpoint":row[1],"calls":int(row[2]),
                "settled_usd":f"{int(row[3] or 0)/1000000:.6f}",
                "unsettled_reserved_usd":f"{int(row[4] or 0)/1000000:.6f}"})
        result["api_usage"]={"day":summary("day",day),"month":summary("month",month),
            "by_model_month":by_model,
            "mission_usage_rows":db.execute("SELECT COUNT(*) FROM api_mission_usage").fetchone()[0]
                if "api_mission_usage" in tables else None,
            "mission_keys_exposed":False}
        return result

def available_models(env):
    key=env.get("HJOPS_AI_API_KEY") or env.get("OPENAI_API_KEY")
    base=env.get("HJOPS_AI_BASE_URL") or "https://api.openai.com/v1"
    if not key:return {"status":"credential not configured"}
    url=urlsplit(base)
    if url.scheme!="https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        return {"status":"provider URL requires manual review; no request sent"}
    try:
        req=Request(base.rstrip("/")+"/models",headers={"Authorization":"Bearer "+key,"Accept":"application/json"})
        with build_opener(ProxyHandler({}),NoRedirect()).open(req,timeout=20) as res:
            raw=res.read(2*1024*1024+1)
        if len(raw)>2*1024*1024:raise ValueError("response too large")
        rows=json.loads(raw)["data"]
        models=sorted({x["id"] for x in rows if isinstance(x,dict) and isinstance(x.get("id"),str) and MODEL.fullmatch(x["id"])})
        return {"status":"catalog retrieved","total":len(models),"models":models[:200],"truncated":len(models)>200}
    except HTTPError as exc:return {"status":"HTTP "+str(exc.code)}
    except Exception as exc:return {"status":type(exc).__name__}

def telegram_identity(env):
    """Optional read-only Telegram getMe probe; never sends a message or logs the token."""
    token=env.get("HJOPS_TELEGRAM_BOT_TOKEN","")
    expected=env.get("HJOPS_EXPECTED_BOT_USERNAME","").lstrip("@").strip()
    if not token:return {"status":"credential_not_configured"}
    if not re.fullmatch(r"\\d{5,}:[A-Za-z0-9_-]{20,}",token):
        return {"status":"invalid_credential_format","request_sent":False}
    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}",expected):
        return {"status":"expected_username_not_configured","request_sent":False}
    try:
        req=Request("https://api.telegram.org/bot"+token+"/getMe",
                    headers={"Accept":"application/json"},method="GET")
        with build_opener(ProxyHandler({}),NoRedirect()).open(req,timeout=10) as response:
            raw=response.read(65537)
        if len(raw)>65536:return {"status":"response_too_large"}
        data=json.loads(raw)
        result=data.get("result") if isinstance(data,dict) and data.get("ok") is True else None
        if not isinstance(result,dict):return {"status":"api_rejected_credential"}
        username=result.get("username");bot_id=result.get("id")
        if result.get("is_bot") is not True or not isinstance(username,str) or type(bot_id) is not int:
            return {"status":"invalid_bot_identity_response"}
        matched=username.casefold()==expected.casefold()
        return {"status":"verified" if matched else "wrong_bot_identity",
                "username":username,"id":bot_id,"expected_username_match":matched}
    except HTTPError as exc:
        return {"status":"HTTP "+str(exc.code)}
    except Exception as exc:
        return {"status":type(exc).__name__}


def inventory(list_models=False,check_telegram=False):
    units={n:unit(n) for n in UNITS}
    main_env=env_for(units[SERVICE].get("MainPID","0"))
    worker_env=env_for(units[AGENT_SERVICE].get("MainPID","0"))
    effective=worker_env or main_env
    models={k:effective[k] for k in ("HJOPS_MODEL","HJOPS_DIALOGUE_MODEL","HJOPS_VOICE_MODEL","HJOPS_VISION_MODEL")
            if MODEL.fullmatch(effective.get(k,""))}
    result={"revision":run("git","-C",str(APP),"rev-parse","HEAD"),
            "tracked_clean":not bool(run("git","-C",str(APP),"status","--porcelain","--untracked-files=no")),
            "shallow":run("git","-C",str(APP),"rev-parse","--is-shallow-repository"),
            "units":units,
            "main_bot":{"service":SERVICE,"environment_available":bool(main_env),
                        "flags":safe_flags(main_env),
                        "credential_present":{"telegram_bot":bool(main_env.get("HJOPS_TELEGRAM_BOT_TOKEN")),
                            "expected_username":bool(main_env.get("HJOPS_EXPECTED_BOT_USERNAME"))}},
            "agent_worker":{"service":AGENT_SERVICE,"active":bool(worker_env),
                "flags":safe_flags(worker_env),
                "configuration":agent_configuration(worker_env) if worker_env else {"status":"not_running"}},
            "configured_models":models,
            "flags":safe_flags(effective),
            "agent_configuration":agent_configuration(effective) if worker_env else {"status":"agent_worker_not_running"},
            "configuration_present":{k:bool(worker_env.get(k)) for k in ("HJOPS_AGENT_MODELS_JSON","HJOPS_API_RATES_JSON",
                "HJOPS_AGENT_MISSION_USD","HJOPS_API_DAILY_USD","HJOPS_API_MONTHLY_USD","HJOPS_FOUNDATION_DB")},
            "credential_present":{"AI":bool(worker_env.get("HJOPS_AI_API_KEY") or worker_env.get("OPENAI_API_KEY")),
                "Mini_App_read":bool(worker_env.get("HJOPS_JACKCLUB_READ_TOKEN")),
                "Mini_App_rating":bool(worker_env.get("HJOPS_JACKCLUB_RATING_WRITE_TOKEN")),
                "Mini_App_schedule":bool(worker_env.get("HJOPS_JACKCLUB_SCHEDULE_WRITE_TOKEN"))},
            "database":database_info(effective),
            "foundation_database":foundation_database_info(effective),
            "free_bytes":{p:shutil.disk_usage(p).free for p in ("/opt","/var/lib","/root")},
            "python":run(str(APP/".venv/bin/python"),"--version")}
    if list_models:
        result["api_catalog"]=available_models(worker_env) if worker_env else {"status":"agent worker not running; no request sent"}
    if check_telegram:
        result["telegram_identity"]=telegram_identity(main_env)
    else:
        result["telegram_identity"]={"status":"not_requested"}
    return result

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--list-models",action="store_true",help="GET configured provider model catalog, no inference")
    parser.add_argument("--check-telegram",action="store_true",help="GET Telegram getMe only; verifies bot identity, sends no messages")
    args=parser.parse_args()
    if os.geteuid()!=0:raise SystemExit("Run as root to inspect process configuration without printing secrets.")
    try: print(json.dumps(inventory(args.list_models,args.check_telegram),ensure_ascii=False,indent=2))
    except Exception as exc:raise SystemExit("Preflight failed: "+type(exc).__name__) from None

if __name__=="__main__":main()
