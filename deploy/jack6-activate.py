#!/usr/bin/env python3
"""Activate already-staged JACK6, with a shared $1/day local API budget.
Root-only, no paid requests in validation, no new code checkout.
Only approved configuration paths are created; failure restores existing units.
"""
from __future__ import annotations
import fcntl
import hashlib
import json
import os
import pwd
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

APP=Path("/opt/hi-jack-ops-agent-test")
REV="26ed4e67ca2eb8ce98ba170d208219561722271e"
MAIN="hi-jack-ops-agent-test.service"
OWNER="hjops-owner-worker.service"
RATING="hjops-rating-worker.service"
AGENT="hjops-agent-worker.service"
OLD=[MAIN,OWNER,RATING]
ALL=OLD+[AGENT]
PAUSED=["hi-jack-ops-"+x+s for x in ("developer","dev-installer","updater") for s in (".service",".timer")]
COMMON=Path("/etc/hi-jack-ops-jack6.env")
WORKER=Path("/etc/hi-jack-ops-agent-worker.env")
UNIT=Path("/etc/systemd/system")/AGENT
DROPS=[Path("/etc/systemd/system")/(u+".d")/"zzzz-jack6-runtime.conf" for u in ALL]
OLD_DROPS=[p.with_name("zz-jack6-runtime.conf") for p in DROPS]
SOL="gpt-6.2-sol"
VOICE="gpt-4o-mini-transcribe"
# These exact flags are default-off in the staged runtime. Preserve an
# existing systemd UnsetEnvironment hardening directive for them.
DEFAULT_OFF=frozenset({"HJOPS_UPDATES_ENABLED","HJOPS_DEVELOPER_ENABLED",
    "HJOPS_AGENT_WRITE_ENABLED","HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED"})

class Stop(RuntimeError):
    """Only operator-safe messages; never include env values."""

def say(*args):
    print(*args,flush=True)

def cmd(*args,check=True,**kw):
    return subprocess.run(args,check=check,**kw)

def show(unit,key):
    return subprocess.check_output(
        ["systemctl","--no-pager","show",unit,"-p",key,"--value"],
        text=True).strip()

def active(unit):
    return cmd("systemctl","is-active","--quiet",unit,check=False).returncode==0

def service_env(unit):
    pid=int(show(unit,"MainPID"))
    if pid<=1:raise Stop("Service has no running MainPID: "+unit)
    try:
        raw=(Path("/proc")/str(pid)/"environ").read_bytes()
    except OSError:raise Stop("Cannot read running environment: "+unit) from None
    return dict(x.decode().split("=",1) for x in raw.split(b"\0") if b"=" in x)

def environment_line(key,value):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*",key):
        raise Stop("Invalid environment key")
    value=str(value)
    if any(c in value for c in ("\r","\n","\0")):
        raise Stop("Unsupported control character in "+key)
    # systemd EnvironmentFile syntax, NOT shell quoting. Single quotes are
    # literal, including JSON double quotes, backslashes, dollar signs.
    if "'" not in value:return key+"='"+value+"'\n"
    return key+'="'+value.replace("\\","\\\\").replace('"','\\"').replace("$","\\$").replace("\u0060","\\\u0060")+'"\n'

def write_new(path,content,mode,created):
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o755)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode)
    created.append(path)
    with os.fdopen(fd,"w") as f:
        f.write(content);f.flush();os.fsync(f.fileno())
    path.chmod(mode)

def write_env(path,env,created):
    write_new(path,"".join(environment_line(k,v) for k,v in sorted(env.items())),0o600,created)

def config(env):
    profiles={t:{"model":SOL,"effort":e,"max_output":n} for t,e,n in (
        ("fast","low",2048),("standard","medium",4096),("reasoning","high",8192))}
    rates={SOL:{"input_per_million":2,"output_per_million":10,"media_reserve_usd":0.20},
           VOICE:{"input_per_million":1.25,"output_per_million":5,"media_reserve_usd":0.02}}
    common={"HJOPS_AGENT_ENABLED":"true","HJOPS_AGENT_WRITE_ENABLED":"false",
        "HJOPS_API_BUDGET_ENABLED":"true","HJOPS_AGENT_MISSION_USD":"1",
        "HJOPS_API_DAILY_USD":"1","HJOPS_API_MONTHLY_USD":"31",
        "HJOPS_AGENT_MODELS_JSON":json.dumps(profiles,separators=(",",":")),
        "HJOPS_API_RATES_JSON":json.dumps(rates,separators=(",",":")),
        "HJOPS_MODEL":SOL,"HJOPS_STRATEGY_MODEL":SOL,"HJOPS_DIALOGUE_MODEL":SOL,
        "HJOPS_VISION_MODEL":SOL,"HJOPS_VOICE_MODEL":VOICE,
        "HJOPS_FOUNDATION_DB":env["HJOPS_FOUNDATION_DB"],
        "HJOPS_DEVELOPER_ENABLED":"false","HJOPS_UPDATES_ENABLED":"false",
        "HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED":"false"}
    allowed={"HJOPS_AI_API_KEY","OPENAI_API_KEY","OPENAI_ORG_ID","OPENAI_PROJECT_ID",
        "HJOPS_AI_BASE_URL","HJOPS_MODEL","HJOPS_DATABASE_PATH","HJOPS_FOUNDATION_DB",
        "HJOPS_EXPECTED_BOT_USERNAME","HJOPS_OWNER_USER_ID","HJOPS_CHANNEL_IDS",
        "HJOPS_TASK_APPROVER_IDS","HJOPS_IIKO_DATABASE","HJOPS_IIKO_ORGANIZATION",
        "HJOPS_IIKO_AUDIT_CONFIG","HJOPS_JACKSIDE_CACHE","HJOPS_JACKCLUB_READ_TOKEN"}
    worker={k:v for k,v in env.items() if k in allowed or (
        k.startswith("HJOPS_") and
        (k.endswith(("_CHAT_IDS","_ENABLED")) or k.startswith("HJOPS_JACKCLUB_")) and
        not any(x in k for x in ("TOKEN","PASSWORD","SECRET","API_KEY")))}
    worker.update({"HJOPS_JACKCLUB_RATING_WRITE_ENABLED":"false",
        "HJOPS_JACKCLUB_STAGE_WRITE_ENABLED":"false","HJOPS_UPDATES_ENABLED":"false",
        "HJOPS_DEVELOPER_ENABLED":"false","PYTHONDONTWRITEBYTECODE":"1"})
    return common,worker

def mismatches(actual,expected):
    return [k for k in sorted(expected) if actual.get(k)!=expected[k]
            and not (k in DEFAULT_OFF and expected[k]=="false" and k not in actual)]

def validate_config(worker,common):
    u=pwd.getpwnam("hjops")
    # No runuser/PATH dependency; no real API call.
    cmd(str(APP/".venv/bin/python"),"-c",
        "from ops_agent.agent_models import catalog; from ops_agent.core import Settings; "
        "s=Settings.from_env(); assert s.ai_enabled and s.sending_enabled; "
        "assert s.owner_user_id>0; print('Profiles validated:', ', '.join(catalog()))",
        env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","HOME":"/tmp",**worker,**common},
        cwd=APP,user=u.pw_uid,group=u.pw_gid,extra_groups=os.getgrouplist("hjops",u.pw_gid))

def check_queue(db):
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    checks={"jc_rating_work":("status",("pending","running","queued_send")),
            "owner_cross_jobs":("status",("pending","running","queued_send","working")),
            "agent_missions":("status",("route","plan","execute","executing","waiting_delivery","waiting_schedule","waiting_domain","waiting_developer","wait_approval","wait_model","wait_question"))}
    for table,(col,states) in checks.items():
        if table in tables and db.execute(
            "SELECT 1 FROM "+table+" WHERE "+col+" IN ("+",".join("?" for _ in states)+") LIMIT 1",states).fetchone():
            raise Stop("Active queue: "+table)

def open_read(path):
    return closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5))

def probe(common,worker):
    # Test the actual systemd environment-file parser with a harmless transient
    # process before touching any live service. Separate probes avoid repeated
    # D-Bus EnvironmentFiles assignments on older systemd versions.
    def check_file(path,expected):
        keys=sorted(expected)
        digest=hashlib.sha256(json.dumps(expected,sort_keys=True,separators=(",",":")).encode()).hexdigest()
        check=("import os,json,hashlib,sys; keys=json.loads(sys.argv[1]); "
               "d={k:os.environ.get(k) for k in keys}; "
               "assert hashlib.sha256(json.dumps(d,sort_keys=True,separators=(',',':')).encode()).hexdigest()==sys.argv[2]; "
               "assert not os.environ.get('HJOPS_TELEGRAM_BOT_TOKEN'); print('systemd environment parser: OK')")
        cmd("systemd-run","--quiet","--wait","--pipe","--collect",
            "-p","User=hjops","-p","Group=hjops",
            "-p","EnvironmentFile="+str(path),
            "/usr/bin/python3","-c",check,json.dumps(keys),digest)
    check_file(COMMON,common)
    # Verify exact parsing including credentials without printing their values.
    check_file(WORKER,worker)

def check_order(unit):
    # systemctl formats each EnvironmentFile as path (ignore_errors=no).
    files=re.findall(r"(\S+)\s+\(ignore_errors=(?:yes|no)\)",show(unit,"EnvironmentFiles"))
    if not files or files[-1]!=str(COMMON):
        raise Stop("Common EnvironmentFile is not last: "+unit)
    # The systemd UnsetEnvironment directive runs after all EnvironmentFiles.
    removed=show(unit,"UnsetEnvironment")
    if removed:
        for k in COMMON_KEYS:
            if re.search(r"(?<![A-Za-z0-9_])"+re.escape(k)+r"(?![A-Za-z0-9_])",removed):
                if k in DEFAULT_OFF:
                    say("Preserving default-off UnsetEnvironment:",unit,k)
                    continue
                raise Stop("UnsetEnvironment conflicts: "+unit+" "+k)

COMMON_KEYS=()

def verify_effective(unit,expected):
    actual=service_env(unit)
    wrong=mismatches(actual,expected)
    if wrong:raise Stop("Effective configuration mismatch: "+unit+" "+", ".join(wrong))
    if unit==AGENT and any(actual.get(k) for k in (
        "HJOPS_TELEGRAM_BOT_TOKEN","HJOPS_JACKCLUB_RATING_WRITE_TOKEN",
        "HJOPS_JACKCLUB_STAGE_WRITE_TOKEN","HJOPS_JACKCLUB_SCHEDULE_WRITE_TOKEN")):
        raise Stop("Unexpected privileged credential in agent worker")
    say("Effective configuration OK:",unit)

def main():
    global COMMON_KEYS
    if os.geteuid()!=0:raise Stop("Run as root")
    os.umask(0o077)
    lock=os.open("/run/lock/hjops-dev-installer.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        activate()
    finally:os.close(lock)

def activate():
    global COMMON_KEYS
    if subprocess.check_output(["git","-C",str(APP),"rev-parse","HEAD"],text=True).strip()!=REV:
        raise Stop("Unexpected staged code revision; no changes")
    if subprocess.check_output(["git","-C",str(APP),"status","--porcelain","--untracked-files=no"],text=True).strip():
        raise Stop("Tracked worktree not clean")
    if any(active(u) for u in PAUSED+[AGENT]):raise Stop("Developer/updater or new worker already active")
    if any(p.exists() or p.is_symlink() for p in [COMMON,WORKER,UNIT,*DROPS,*OLD_DROPS]):
        raise Stop("Activation files already exist; do not overwrite")
    if not all(active(u) for u in OLD):raise Stop("Existing runtime is not fully active")
    envs={u:service_env(u) for u in OLD}
    env=envs[MAIN]
    for e in envs.values():
        for key in ("HJOPS_AI_BASE_URL","OPENAI_BASE_URL"):
            if e.get(key,"").rstrip("/") not in ("","https://api.openai.com/v1"):
                raise Stop("Custom API endpoint; agreed rates need verification")
        if e.get("HJOPS_AGENT_ENABLED")=="true" or e.get("HJOPS_AGENT_WRITE_ENABLED")=="true":
            raise Stop("Existing agent configuration already enabled")
    common,worker=config(env);COMMON_KEYS=tuple(common)
    if any(common.get(k)!="false" for k in DEFAULT_OFF):
        raise Stop("Expected default-off safety configuration")
    db=Path(env["HJOPS_DATABASE_PATH"])
    data=Path("/var/lib/hi-jack-ops-agent-test").resolve()
    for p in (db,Path(common["HJOPS_FOUNDATION_DB"])):
        if not p.resolve().is_relative_to(data):raise Stop("Unexpected database location")
    with open_read(db) as c:check_queue(c)
    validate_config(worker,common)
    created=[];stopped=False;enabled=False;timer_disabled=[]
    try:
        write_env(COMMON,common,created);write_env(WORKER,worker,created)
        write_new(UNIT,(APP/"deploy/systemd/hjops-agent-worker.service").read_text(),0o644,created)
        for p in DROPS:write_new(p,"[Service]\nEnvironmentFile="+str(COMMON)+"\n",0o644,created)
        cmd("systemctl","daemon-reload")
        for u in ALL:check_order(u)
        probe(common,worker)
        # Recheck queue and inactive deployment services immediately before stop.
        if any(active(u) for u in PAUSED+[AGENT]):raise Stop("Concurrent deployment activity")
        with open_read(db) as c:check_queue(c)
        say("=== START JACK6 RUNTIME ===")
        stopped=True
        for u in reversed(OLD):cmd("systemctl","stop",u)
        since=time.time()
        # Verify each process environment as soon as it is started, not after
        # all services have restarted. Retry only process-start races.
        for u in ALL:
            cmd("systemctl","start",u)
            deadline=time.monotonic()+15
            while True:
                pid=int(show(u,"MainPID"))
                try:
                    running=active(u) and pid>1 and os.path.samefile(
                        Path("/proc")/str(pid)/"exe",APP/".venv/bin/python")
                except OSError:running=False
                if running:break
                if time.monotonic()>deadline:raise Stop("Python process not active: "+u)
                time.sleep(0.5)
            verify_effective(u,common)
        checks={
            MAIN:"SELECT updated FROM foundation_health WHERE component='poller' AND phase IN ('idle','getUpdates')",
            OWNER:"SELECT updated FROM owner_cross_health WHERE id=1",
            RATING:"SELECT updated FROM jc_rating_worker_health WHERE id=1",
            AGENT:"SELECT updated FROM foundation_health WHERE component='agent_runtime' AND phase IN ('ready','idle','working')"}
        deadline=time.monotonic()+150
        while True:
            with open_read(db) as c:
                rows={u:c.execute(q).fetchone() for u,q in checks.items()}
            missing=[u for u,row in rows.items() if not row or not since<=row[0]<=time.time()+5 or time.time()-row[0]>120]
            if not missing:break
            if time.monotonic()>deadline:raise Stop("Fresh heartbeat missing: "+", ".join(missing))
            time.sleep(2)
        for u in ALL:
            if not active(u):raise Stop("Service stopped: "+u)
            verify_effective(u,common)
        cmd("systemctl","enable",AGENT);enabled=True
        # Prevent old unattended developer/updater timers from resuming at boot.
        for u in PAUSED:
            if u.endswith(".timer") and show(u,"UnitFileState")=="enabled":
                cmd("systemctl","disable",u);timer_disabled.append(u)
        say("=== JACK6 AGENT CORE ACTIVATED ===")
        say("SOL only; DAILY 1 USD; MONTHLY 31 USD; MISSION 1 USD; READ ONLY")
        say("All four services active, fresh heartbeats and effective settings verified.")
    except BaseException as e:
        # Never print raw provider output or a command environment on failures.
        say("ACTIVATION FAILED:",str(e) if isinstance(e,Stop) else type(e).__name__)
        if stopped:
            cmd("systemctl","stop",AGENT,check=False)
            if enabled:cmd("systemctl","disable",AGENT,check=False)
            for u in reversed(OLD):cmd("systemctl","stop",u,check=False)
        for p in reversed(created):p.unlink(missing_ok=True)
        cmd("systemctl","daemon-reload",check=False)
        for u in timer_disabled:cmd("systemctl","enable",u,check=False)
        if stopped:
            for u in OLD:cmd("systemctl","start",u,check=False)
            ok=all(active(u) for u in OLD)
            say("Rollback services active:",ok)
        else:say("No running services changed.")
        raise SystemExit(1) from None

if __name__=="__main__":
    try:main()
    except Stop as e:say("STOP:",str(e));sys.exit(1)
    except Exception as e:say("STOP:",type(e).__name__);sys.exit(1)
