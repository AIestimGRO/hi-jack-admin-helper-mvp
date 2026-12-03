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
from pathlib import Path
from contextlib import closing
from urllib.parse import urlsplit
from urllib.request import Request,build_opener,HTTPRedirectHandler,ProxyHandler
from urllib.error import HTTPError

APP=Path("/opt/hi-jack-ops-agent-test")
SERVICE="hi-jack-ops-agent-test.service"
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

def inventory(list_models=False):
    units={n:unit(n) for n in UNITS};main=units[SERVICE]
    env=env_for(main.get("MainPID","0"))
    models={k:env[k] for k in ("HJOPS_MODEL","HJOPS_DIALOGUE_MODEL","HJOPS_VOICE_MODEL","HJOPS_VISION_MODEL") if MODEL.fullmatch(env.get(k,""))}
    flags={k:env.get(k,"unset") if env.get(k,"unset") in ("true","false","unset") else "other" for k in (
        "HJOPS_AI_ENABLED","HJOPS_SENDING_ENABLED","HJOPS_OWNER_CONTROL_V2_ENABLED","HJOPS_OWNER_CONTROL_ENABLED",
        "HJOPS_RATING_WORKER_ENABLED","HJOPS_STAFF_COMPACT_ENABLED","HJOPS_DEVELOPER_ENABLED",
        "HJOPS_API_BUDGET_ENABLED","HJOPS_AGENT_ENABLED","HJOPS_AGENT_WRITE_ENABLED","HJOPS_FILES_ENABLED",
        "HJOPS_IIKO_ENABLED","HJOPS_JACKCLUB_ENABLED","HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED")}
    result={"revision":run("git","-C",str(APP),"rev-parse","HEAD"),
            "tracked_clean":not bool(run("git","-C",str(APP),"status","--porcelain","--untracked-files=no")),
            "shallow":run("git","-C",str(APP),"rev-parse","--is-shallow-repository"),
            "units":units,"configured_models":models,"flags":flags,
            "configuration_present":{k:bool(env.get(k)) for k in ("HJOPS_AGENT_MODELS_JSON","HJOPS_API_RATES_JSON",
                "HJOPS_AGENT_MISSION_USD","HJOPS_API_DAILY_USD","HJOPS_API_MONTHLY_USD","HJOPS_FOUNDATION_DB")},
            "credential_present":{"AI":bool(env.get("HJOPS_AI_API_KEY") or env.get("OPENAI_API_KEY")),
                "Mini_App_read":bool(env.get("HJOPS_JACKCLUB_READ_TOKEN")),
                "Mini_App_rating":bool(env.get("HJOPS_JACKCLUB_RATING_WRITE_TOKEN")),
                "Mini_App_schedule":bool(env.get("HJOPS_JACKCLUB_SCHEDULE_WRITE_TOKEN"))},
            "database":database_info(env),
            "free_bytes":{p:shutil.disk_usage(p).free for p in ("/opt","/var/lib","/root")},
            "python":run(str(APP/".venv/bin/python"),"--version")}
    if list_models:result["api_catalog"]=available_models(env)
    return result

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--list-models",action="store_true",help="GET configured provider model catalog, no inference")
    args=parser.parse_args()
    if os.geteuid()!=0:raise SystemExit("Run as root to inspect process configuration without printing secrets.")
    try: print(json.dumps(inventory(args.list_models),ensure_ascii=False,indent=2))
    except Exception as exc:raise SystemExit("Preflight failed: "+type(exc).__name__) from None

if __name__=="__main__":main()
