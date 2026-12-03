#!/usr/bin/python3
"""Root-owned installer. It does NOT import or execute the candidate as root.
Only a CI-passed, owner-approved PR merge with an exact tree can be installed.
The runtime service itself always runs as hjops.
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import stat
import sqlite3
import subprocess
import time
import urllib.request
import urllib.parse
from pathlib import Path

REPO=Path("/opt/hi-jack-ops-agent-test")
SPOOL=Path("/var/lib/hi-jack-ops-developer")
DATA=Path("/var/lib/hi-jack-ops-agent-test")
LEDGER=Path("/var/lib/hjops-dev-control")
ORIGIN="https://github.com/AIestimGRO/hi-jack-admin-helper-mvp.git"
BASE="feature/jack6-agent-runtime"
API="https://api.github.com/repos/AIestimGRO/hi-jack-admin-helper-mvp"
WORKFLOW=".github/workflows/hi-jack-ops-regression.yml"
SERVICE="hi-jack-ops-agent-test.service"
WORKERS=("hjops-owner-worker.service","hjops-rating-worker.service","hjops-agent-worker.service")
WORKER_HEALTH={WORKERS[0]:"owner_cross_health",WORKERS[1]:"jc_rating_worker_health",WORKERS[2]:"foundation_health"}
ALLOWED={f"ops_agent/{x}.py" for x in "ai dialogue filedesk iiko_analytics iiko_bridge manager memory_v2 report_profiles writing".split()}
SHA=re.compile(r"[0-9a-f]{40}")
ENV={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","HOME":"/nonexistent","LANG":"C.UTF-8","GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":"/dev/null","GIT_TERMINAL_PROMPT":"0","PYTHONDONTWRITEBYTECODE":"1"}
class InstallError(RuntimeError): pass
class CIPending(InstallError): pass
def command(args,timeout=60):
    try:
        p=subprocess.run(args,cwd=REPO,env=ENV,capture_output=True,text=True,timeout=timeout,check=False)
    except (OSError,subprocess.TimeoutExpired): raise InstallError(f"Команда {Path(args[0]).name} не завершилась.") from None
    if p.returncode: raise InstallError(f"Команда {Path(args[0]).name} завершилась с ошибкой.")
    return p.stdout.strip()
def git(*args):
    return command(["/usr/bin/git","-c","core.hooksPath=/dev/null","-c","core.fsmonitor=false","-c","submodule.recurse=false","-c","fetch.recurseSubmodules=false","-c","gc.auto=0","-c","maintenance.auto=false",*args],timeout=120)
def system(*args):
    return command(["/usr/bin/systemctl",*args])
def safe_dir(path,*,writable=False):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    s=os.fstat(fd)
    if s.st_uid!=0 or s.st_mode&0o002 or (not writable and s.st_mode&0o020):
        os.close(fd);raise InstallError("Недопустимые права каталога установки.")
    return fd
def read_json(fd,name):
    f=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
    with os.fdopen(f,"rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode): raise InstallError("Некорректный файл запроса.")
        raw=stream.read(16385)
    if len(raw)>16384: raise InstallError("Запрос слишком большой.")
    return json.loads(raw)
def write_result(fd,name,obj):
    tmp="."+name+"."+str(os.getpid())
    f=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o640,dir_fd=fd)
    try:
        with os.fdopen(f,"wb") as stream:
            stream.write(json.dumps(obj,ensure_ascii=False).encode());stream.flush();os.fsync(stream.fileno())
        os.rename(tmp,name,src_dir_fd=fd,dst_dir_fd=fd)
    finally:
        with contextlib.suppress(FileNotFoundError): os.unlink(tmp,dir_fd=fd)
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**kw): return None
def api(path,body=None,*,method=None):
    headers={"Accept":"application/vnd.github+json","User-Agent":"JACK-pinned-installer"}
    token=os.getenv("HJDEV_GITHUB_TOKEN","")
    if body is not None:
        if not token: raise InstallError("Нет токена для синхронизации GitHub.")
        headers.update({"Authorization":"Bearer "+token,"Content-Type":"application/json"})
    elif token:
        headers["Authorization"]="Bearer "+token
    req=urllib.request.Request(API+path,data=None if body is None else json.dumps(body).encode(),headers=headers,method=method)
    try:
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=30) as f:
            raw=f.read(4*1024*1024+1)
        if len(raw)>4*1024*1024: raise ValueError()
        return json.loads(raw)
    except (OSError,ValueError): raise InstallError("Не удалось независимо подтвердить GitHub и CI.") from None
def control_state():
    try:
        # The bot owns this directory; the developer worker has read-only access.
        fd=os.open(SPOOL/"control",os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try: x=read_json(fd,"state.json")
        finally: os.close(fd)
    except FileNotFoundError: return {"epoch":0,"action":"resume"}
    except (OSError,ValueError,InstallError): return {"epoch":-1,"action":"stop"}
    if not isinstance(x,dict) or type(x.get("epoch")) is not int or x["epoch"]<0 or x.get("action") not in {"stop","rollback","resume"}:
        return {"epoch":-1,"action":"stop"}
    return x
def guard(job):
    ctl=control_state()
    if ctl["action"]!="resume" or ctl["epoch"]!=job.get("epoch",0):
        raise InstallError("Установка отменена аварийной остановкой.")
    if ctl["epoch"]>0:
        ack=previous_ack()
        if ack.get("epoch")!=ctl["epoch"] or ack.get("action")!="resume" or ack.get("status")!="done":
            raise InstallError("Возобновление разработки ещё не подтверждено.")
def record_release(job,status,services=None):
    services=list(services or (SERVICE,))
    if not services or services[0]!=SERVICE or not set(services)<={SERVICE,*WORKERS}:raise InstallError("Недопустимый список служб.")
    fd=safe_dir(LEDGER)
    try:
        if status=="installing":
            write_result(fd,"pending.json",{"job":job,"status":status,"services":services})
        elif status=="aborted":
            write_result(fd,"aborted.json",{"job":job,"status":status,"services":services,"epoch":control_state()["epoch"]})
            with contextlib.suppress(FileNotFoundError): os.unlink("pending.json",dir_fd=fd)
        else:
            write_result(fd,"last.json",{"job":job,"status":status,"services":services})
            with contextlib.suppress(FileNotFoundError): os.unlink("pending.json",dir_fd=fd)
    finally: os.close(fd)
def ledger_entry(name):
    fd=safe_dir(LEDGER)
    try:
        try: return read_json(fd,name)
        except FileNotFoundError: return {}
    finally: os.close(fd)
def last_release():
    return ledger_entry("last.json")
def ack_control(ctl,message,*,resume_blocked=False):
    fd=safe_dir(SPOOL/"install_results")
    try: write_result(fd,"control.json",{"epoch":ctl["epoch"],"action":ctl["action"],"status":"done","message":message,"resume_blocked":resume_blocked})
    finally: os.close(fd)
def previous_ack():
    fd=safe_dir(SPOOL/"install_results")
    try:
        try: return read_json(fd,"control.json")
        except FileNotFoundError: return {}
    finally: os.close(fd)
def needs_reconcile():
    # The local branch and remote branch may differ after rollback or a merge
    # interrupted by emergency stop. Never silently reinstall the rejected code.
    try:
        actual=git("rev-parse","HEAD")
        remote=api("/git/ref/heads/"+BASE)["object"]["sha"]
        return actual!=remote
    except Exception: return True
def stop_worker():
    system("stop","hi-jack-ops-developer.timer")
    system("stop","hi-jack-ops-developer.service")
def control_once():
    ctl=control_state()
    if ctl["epoch"]<0:
        stop_worker();return
    if ctl["epoch"]==0 and ctl["action"]=="resume": return
    ack=previous_ack()
    if ack.get("epoch")==ctl["epoch"] and ack.get("action")==ctl["action"] and ack.get("status")=="done": return
    if ctl["action"] in ("stop","rollback"):
        stop_worker()
        if ctl["action"]=="stop":
            # The installer owns its lock; wait for any active deployment to
            # finish its safety rollback before acknowledging the stop.
            with open("/run/lock/hjops-dev-installer.lock","a") as lock:
                try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError: return
                if control_state()!=ctl: return
                ack_control(ctl,"Разработка принудительно остановлена. Старые поручения и кнопки отменены.",resume_blocked=needs_reconcile())
        # rollback is handled by the serialized installer, not this unit.
        return
    if ack.get("epoch")!=ctl["epoch"] or ack.get("status")!="done" or ack.get("resume_blocked") or needs_reconcile():
        # Keep fail-closed if a resumed state is inconsistent with root's ack.
        stop_worker()
        return
    system("start","hi-jack-ops-developer.timer")
    ack_control(ctl,"Разработка возобновлена. Новые поручения принимаются.")
def manual_rollback():
    aborted=ledger_entry("aborted.json")
    if aborted.get("epoch")==control_state()["epoch"] and aborted.get("job",{}).get("base")==git("rev-parse","HEAD"):
        if not healthy(time.time()-300): raise InstallError("Предыдущий код восстановлен, но бот не подтвердил работоспособность.")
        return "Текущая установка уже прервана; предыдущий код восстановлен. Повторный откат не выполнялся."
    pending=ledger_entry("pending.json")
    entry=pending if pending.get("job",{}).get("merged")==git("rev-parse","HEAD") else last_release()
    job=entry.get("job")
    if entry.get("status") not in {"installed","installing"} or not isinstance(job,dict):
        raise InstallError("Нет сохранённого релиза для отката. Рабочий код не изменён.")
    validate_request(job,job.get("id"))
    previous=job["base"];current=job["merged"]
    if git("status","--porcelain","--untracked-files=no"): raise InstallError("Есть локальные изменения; автоматический откат запрещён.")
    if git("rev-parse","HEAD")!=current: raise InstallError("Текущая версия не совпадает с последним сохранённым релизом.")
    validate_diff(job)
    names=validated_services(entry.get("services",[SERVICE]))
    active=service_group()
    names=validated_services([SERVICE,*[n for n in WORKERS if n in names or n in active]])
    stop_group(names)
    try:
        saved=backup()
        git("reset","--hard",previous)
        since=time.time();start_group(names)
        if not group_healthy(names,since): raise InstallError("Предыдущий код не подтвердил рабочий цикл служб.")
    except Exception as exc:
        # Do not automatically reinstall the explicitly rejected candidate.
        # If backup failed before switching code, restart the existing service.
        try:
            for name in names:
                if system("is-active",name)!="active":system("start",name)
        except Exception: pass
        raise InstallError("Откат не подтверждён: "+(str(exc) if isinstance(exc,InstallError) else type(exc).__name__)+". Проверь сервер по SSH.") from None
    record_release(job,"rolled_back",names)
    return f"Откат выполнен: {current[:12]} → {previous[:12]}. Бот подтвердил рабочий цикл Telegram. База не перезаписывалась; копия: {Path(saved).name}. GitHub не изменён."
def reconcile_rollback(ctl):
    """Only restore the exact tree of the release that was just rolled back.
    Never overwrite another commit; persist the proposed revert before pushing.
    """
    if ctl["action"]!="rollback" or control_state()!=ctl: raise InstallError("Команда отката изменилась.")
    if git("status","--porcelain","--untracked-files=no"): raise InstallError("Есть локальные изменения.")
    current=git("rev-parse","HEAD")
    entry=last_release()
    aborted=ledger_entry("aborted.json")
    if aborted.get("epoch")==ctl["epoch"] and aborted.get("job",{}).get("base")==current:
        entry=aborted
    if entry.get("status") not in {"rolled_back","aborted"}: raise InstallError("Нет подтверждённого отката для синхронизации.")
    job=entry["job"];validate_request(job,job["id"])
    base,merged=job["base"],job["merged"]
    if current!=base: raise InstallError("Локальная версия не совпадает с версией отката.")
    validate_diff(job)
    if not healthy(time.time()-300): raise InstallError("Бот не подтвердил работоспособность после отката.")
    tree=git("rev-parse",base+"^{tree}")
    remote=api("/git/ref/heads/"+BASE)["object"]["sha"]
    if remote==base: return "GitHub уже соответствует локальной версии."
    saved=ledger_entry("reconcile.json")
    target=saved.get("target") if saved.get("merged")==merged and saved.get("base")==base else None
    if remote!=merged and remote!=target:
        raise InstallError("В GitHub появились другие коммиты. Автоматическая отмена запрещена.")
    if not target:
        target=api("/git/commits",{"message":f"Rollback JACK PR #{job['pr']} to previous verified tree","tree":tree,"parents":[merged]})["sha"]
        if not SHA.fullmatch(target): raise InstallError("Некорректный SHA отмены.")
        fd=safe_dir(LEDGER)
        try: write_result(fd,"reconcile.json",{"base":base,"merged":merged,"target":target})
        finally: os.close(fd)
    if not isinstance(target,str) or not SHA.fullmatch(target): raise InstallError("Некорректный журнал отмены.")
    commit=api("/git/commits/"+target)
    if commit.get("tree",{}).get("sha")!=tree or [p["sha"] for p in commit.get("parents",[])]!=[merged]:
        raise InstallError("Коммит отмены не совпадает с проверенным деревом.")
    if control_state()!=ctl: raise InstallError("Команда отката изменилась.")
    if remote==merged:
        if api("/git/ref/heads/"+BASE)["object"]["sha"]!=merged: raise InstallError("Ветка изменилась.")
        # No force: a concurrent branch advance makes this update non-fast-forward.
        api("/git/refs/heads/"+BASE,{"sha":target,"force":False},method="PATCH")
    if api("/git/ref/heads/"+BASE)["object"]["sha"]!=target: raise InstallError("GitHub не подтвердил отмену.")
    git("fetch","--no-tags",ORIGIN,"refs/heads/"+BASE)
    if git("rev-parse","FETCH_HEAD")!=target or git("rev-parse",target+"^{tree}")!=tree:
        raise InstallError("Загруженное дерево не совпадает с версией отката.")
    # Current and target trees are identical. Only history advances.
    git("merge","--ff-only",target)
    if git("rev-parse","HEAD")!=target or needs_reconcile(): raise InstallError("Сверка после отмены не прошла.")
    return f"GitHub и сервер синхронизированы новым коммитом {target[:12]}. История сохранена."

def acknowledge_reconciled():
    """Root-only maintenance after a manually verified fast-forward."""
    ctl=control_state();ack=previous_ack()
    if ctl["action"] not in ("stop","rollback") or ctl["epoch"]<0 or ack.get("epoch")!=ctl["epoch"] or ack.get("action")!=ctl["action"] or ack.get("status")!="done":
        raise InstallError("Нет подтверждённой остановки/отката.")
    if needs_reconcile() or git("status","--porcelain","--untracked-files=no"):
        raise InstallError("Версии GitHub и сервера не совпадают.")
    ack_control(ctl,"GitHub и сервер сверены. Разработка остаётся остановленной. /dev_resume")
def validate_request(job,n):
    if not isinstance(job,dict) or type(n) is not int or n<=0 or job.get("id")!=n or type(job.get("epoch",0)) is not int or job.get("epoch",0)<0 or any(type(job.get(k)) is not int or not 0<job[k]<2**63 for k in ("pr","run")):
        raise InstallError("Некорректный запрос установки.")
    if any(not isinstance(job.get(k),str) or not SHA.fullmatch(job[k]) for k in ("base","head","merged")):
        raise InstallError("Некорректные SHA.")
def validate_remote(job):
    pr=api(f"/pulls/{job['pr']}")
    if not pr.get("merged") or pr.get("merge_commit_sha")!=job["merged"] or pr.get("head",{}).get("sha")!=job["head"] or pr.get("base",{}).get("ref")!=BASE:
        raise InstallError("GitHub не подтверждает согласованное слияние.")
    run=api(f"/actions/runs/{job['run']}")
    if (run.get("event")!="pull_request" or run.get("head_sha")!=job["head"] or run.get("status")!="completed" or run.get("conclusion")!="success"
        or run.get("path","").split("@")[0]!=WORKFLOW):
        raise InstallError("Нет успешного профильного CI для согласованного кандидата.")
    links=run.get("pull_requests") or []
    if links and not any(p.get("number")==job["pr"] and p.get("base",{}).get("sha")==job["base"] and p.get("head",{}).get("sha")==job["head"] for p in links):
        raise InstallError("Проверка PR относится к другой базе.")
    # GitHub can erase pull_requests associations after a PR closes.
    # Require fresh independent push CI for the exact merged SHA on BASE,
    # even if the historical PR association is still present.
    query=urllib.parse.urlencode({"head_sha":job["merged"],"branch":BASE,"event":"push","per_page":20})
    rows=api("/actions/workflows/hi-jack-ops-regression.yml/runs?"+query).get("workflow_runs",[])
    matches=[r for r in rows if r.get("head_sha")==job["merged"] and r.get("head_branch")==BASE and r.get("event")=="push" and r.get("path","").split("@")[0]==WORKFLOW]
    if not matches: raise CIPending("Ожидается запуск профильного CI итогового коммита.")
    latest=max(matches,key=lambda r:(r["id"],r.get("run_attempt",1)))
    if latest.get("status")!="completed": raise CIPending("Профильный CI итогового коммита выполняется.")
    if latest.get("conclusion")!="success": raise InstallError("Профильный CI итогового коммита не прошёл. Установка запрещена.")
def validate_diff(job):
    base,head,merged=job["base"],job["head"],job["merged"]
    if git("rev-parse",merged+"^1")!=base or git("rev-parse",merged+"^2")!=head or git("rev-parse",merged+"^{tree}")!=git("rev-parse",head+"^{tree}"):
        raise InstallError("Дерево слияния не совпадает с проверенным кандидатом.")
    rows=git("diff","--no-renames","--name-status",base,merged).splitlines()
    test=f"tests/test_ops_jackdev_{job['id']}.py"
    if not 2<=len(rows)<=5 or "A\t"+test not in rows:
        raise InstallError("Недопустимый состав изменений.")
    for row in rows:
        kind,sep,path=row.partition("\t")
        if not sep or not ((kind=="M" and path in ALLOWED) or (kind=="A" and path==test)):
            raise InstallError("Изменение системного или защищённого файла запрещено.")
        entry=git("ls-tree",merged,"--",path)
        if not re.fullmatch(r"100644 blob [0-9a-f]{40}\t"+re.escape(path),entry):
            raise InstallError("Недопустимый тип файла.")
def backup():
    # SQLite is opened as the service user, never as root. No candidate imports.
    code="""import os,sqlite3,tempfile
os.umask(0o077)
fd,path=tempfile.mkstemp(prefix='pre-jack-dev-',suffix='.sqlite',dir='/var/lib/hi-jack-ops-agent-test/dev-backups')
os.close(fd)
with sqlite3.connect('/var/lib/hi-jack-ops-agent-test/ops.sqlite') as a, sqlite3.connect(path) as b:
    if a.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise RuntimeError('source DB')
    a.backup(b)
    if b.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise RuntimeError('backup DB')
print(path)
"""
    return command(["/usr/sbin/runuser","-u","hjops","--","/usr/bin/python3","-I","-c",code],timeout=120)
def healthy(since,job=None):
    end=time.monotonic()+180
    while time.monotonic()<end:
        if job is not None: guard(job)
        try:
            pid=int(system("show",SERVICE,"-p","MainPID","--value"))
            if pid>0 and system("is-active",SERVICE)=="active":
                fd=os.open(DATA/"developer-health.json",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                with os.fdopen(fd,"rb") as f:
                    if not stat.S_ISREG(os.fstat(f.fileno()).st_mode): raise ValueError()
                    m=json.loads(f.read(4096))
                if m.get("pid")==pid and since<=m.get("at",0)<=time.time()+5:
                    time.sleep(3)
                    return int(system("show",SERVICE,"-p","MainPID","--value"))==pid and system("is-active",SERVICE)=="active"
        except (OSError,ValueError,TypeError,InstallError): pass
        time.sleep(4)
    return False
def service_group():
    """Only the fixed runtime units sharing this source tree; fail closed on
    transitional states. No service name is accepted from a model/request."""
    names=[SERVICE]
    for name in WORKERS:
        state=system("show",name,"-p","ActiveState","--value")
        if state=="active":names.append(name)
        elif state not in ("inactive","failed"):raise InstallError("Переходное состояние службы "+name)
    return names

def validated_services(values):
    if not isinstance(values,list) or not values or values[0]!=SERVICE or len(set(values))!=len(values) or not set(values)<={SERVICE,*WORKERS}:
        raise InstallError("Некорректный сохранённый состав служб.")
    return [SERVICE,*[n for n in WORKERS if n in values]]

def worker_quiet():
    # A busy worker is not a suitable point for a code switch. A race between
    # the check and SIGTERM is handled by the domain journals/recovery, never
    # by restoring an old database or blindly replaying a write.
    path=DATA/"ops.sqlite"
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        tables={x[0] for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        queries={
          "agent_missions":"SELECT 1 FROM agent_missions WHERE status IN ('executing','thinking','execute') LIMIT 1",
          "jc_rating_work":"SELECT 1 FROM jc_rating_work WHERE status IN ('running','claimed','working') LIMIT 1",
          "owner_cross_jobs":"SELECT 1 FROM owner_cross_jobs WHERE status='running' LIMIT 1",
          "agent_delivery":"SELECT 1 FROM agent_delivery WHERE status='sending' LIMIT 1"}
        for table,sql in queries.items():
            if table in tables and db.execute(sql).fetchone():raise CIPending("Есть выполняющиеся операции; обновление отложено.")

def stop_group(names):
    for n in reversed(names):system("stop",n)

def start_group(names):
    for n in names:system("start",n)

def group_healthy(names,since,job=None):
    if not healthy(since,job):return False
    if len(names)==1:return True
    end=time.monotonic()+120
    while time.monotonic()<end:
        if job is not None:guard(job)
        try:
            if all(system("is-active",n)=="active" and int(system("show",n,"-p","MainPID","--value"))>0 for n in names[1:]):
                path=DATA/"ops.sqlite"
                with contextlib.closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
                    stamps={
                        WORKERS[0]:"SELECT updated FROM owner_cross_health WHERE id=1",
                        WORKERS[1]:"SELECT updated FROM jc_rating_worker_health WHERE id=1",
                        WORKERS[2]:"SELECT updated FROM foundation_health WHERE component='agent_runtime'"}
                    values=[db.execute(stamps[n]).fetchone() for n in names[1:]]
                    if all(v and since<=v[0]<=time.time()+5 for v in values):return True
        except (OSError,ValueError,TypeError,sqlite3.Error,InstallError):pass
        time.sleep(3)
    return False

def install(job):
    guard(job)
    validate_remote(job)
    if git("remote","get-url","origin") not in (ORIGIN,ORIGIN[:-4],"git@github.com:AIestimGRO/hi-jack-admin-helper-mvp.git"):
        raise InstallError("Неожиданный origin.")
    if git("status","--porcelain","--untracked-files=no"): raise InstallError("В рабочей копии есть локальные изменения.")
    previous=git("rev-parse","HEAD")
    pending=ledger_entry("pending.json")
    if pending and pending.get("job")!=job:raise InstallError("Есть незавершённое обновление другой версии.")
    names=validated_services(pending["services"]) if pending else service_group()
    if previous==job["merged"]:
        if group_healthy(names,time.time()-300,job):
            record_release(job,"installed",names)
            return "Эта версия уже установлена, рабочий цикл всех служб подтверждён."
        validate_diff(job)
        stop_group(names)
        git("reset","--hard",job["base"])
        since=time.time();start_group(names)
        ok=group_healthy(names,since)
        if ok:record_release(job,"aborted",names)
        raise InstallError("Незавершённая установка отменена. "+("Предыдущий код восстановлен." if ok else "Нужна ручная проверка отката."))
    if previous!=job["base"]: raise InstallError("Рабочая версия не совпадает с утверждённой базой. Нужна ручная сверка.")
    git("fetch","--no-tags",ORIGIN,"refs/heads/"+BASE)
    if git("rev-parse","FETCH_HEAD")!=job["merged"]: raise InstallError("Базовая ветка сдвинулась после слияния.")
    validate_diff(job)
    guard(job)
    if not pending:worker_quiet()
    # Persist the original active runtime group before stopping the first unit.
    record_release(job,"installing",names)
    stopped=False
    try:
        stopped=True;stop_group(names)
        saved=backup()
        guard(job)
        git("merge","--ff-only",job["merged"])
        guard(job)
        since=time.time();start_group(names)
        if not group_healthy(names,since,job):raise InstallError("Не все службы подтвердили свежий рабочий цикл.")
        guard(job)
        record_release(job,"installed",names)
    except Exception as exc:
        ok=True
        try:
            if stopped:
                stop_group(names)
                if git("rev-parse","HEAD")!=previous:git("reset","--hard",previous)
                since=time.time();start_group(names)
                ok=group_healthy(names,since)
                if ok:record_release(job,"aborted",names)
        except Exception:ok=False
        raise InstallError(f"Установка не прошла: {exc if isinstance(exc,InstallError) else type(exc).__name__}. "+("Предыдущий код восстановлен и службы ответили." if ok else "Нужна ручная проверка отката.")+" База автоматически не перезаписывалась.") from None
    return f"Установлено {job['merged'][:12]}. Все участвующие службы подтвердили рабочий цикл. Резервная копия SQLite: {Path(saved).name}."
def once():
    if os.geteuid()!=0: raise SystemExit("installer requires root")
    os.umask(0o022)
    with open("/run/lock/hjops-dev-installer.lock","a") as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return
        ctl=control_state()
        if ctl["action"]=="rollback" and ctl["epoch"]>=0:
            ack=previous_ack()
            if ack.get("epoch")!=ctl["epoch"] or ack.get("action")!="rollback":
                try:
                    stop_worker()
                    # A rollback that already restored code must not roll back a second release.
                    entry=last_release()
                    if entry.get("status")=="rolled_back" and entry.get("job",{}).get("base")==git("rev-parse","HEAD"):
                        message="Предыдущий код уже восстановлен."
                    else:
                        message=manual_rollback()
                    if needs_reconcile():
                        try: message+="\n"+reconcile_rollback(ctl)
                        except InstallError as exc: message+="\nСинхронизация остановлена: "+str(exc)
                except Exception as exc: message=str(exc) if isinstance(exc,InstallError) else "Ошибка отката: "+type(exc).__name__
                ack_control(ctl,message,resume_blocked=needs_reconcile())
            return
        if ctl["action"]!="resume": return
        reqfd=safe_dir(SPOOL/"install_requests",writable=True)
        resfd=safe_dir(SPOOL/"install_results")
        try:
            existing=set(os.listdir(resfd))
            for name in sorted(os.listdir(reqfd)):
                if not re.fullmatch(r"[1-9]\d{0,18}\.json",name) or name in existing: continue
                n=int(name[:-5]);job={}
                try:
                    job=read_json(reqfd,name);validate_request(job,n)
                    message=install(job);ok=True
                except CIPending:
                    # No terminal result; timer retries validation, without touching live code.
                    continue
                except Exception as exc:
                    message=str(exc) if isinstance(exc,InstallError) else "Ошибка отдельной службы установки: "+type(exc).__name__
                    ok=False
                merged=job.get("merged","") if isinstance(job,dict) else ""
                write_result(resfd,name,{"id":n,"merged":merged if isinstance(merged,str) and SHA.fullmatch(merged) else "","ok":ok,"message":message})
                break
        finally: os.close(reqfd);os.close(resfd)
def emergency_cli(action):
    if os.geteuid()!=0: raise SystemExit("requires root")
    ctl=control_state()
    fd=os.open(SPOOL/"control",os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try: write_result(fd,"state.json",{"epoch":max(0,ctl["epoch"])+1,"action":action})
    finally: os.close(fd)
    control_once()
    if action=="rollback":
        # The normal timer will retry if an installation still owns the lock.
        system("start","--no-block","hi-jack-ops-dev-installer.service")
    print("Emergency request recorded:",action)
if __name__=="__main__":
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group()
    group.add_argument("--control",action="store_true")
    group.add_argument("--stop",action="store_true")
    group.add_argument("--rollback",action="store_true")
    group.add_argument("--ack-reconciled",action="store_true")
    args=parser.parse_args()
    if args.ack_reconciled:
        if os.geteuid()!=0: raise SystemExit("requires root")
        acknowledge_reconciled()
        print("GitHub and server reconciled; development remains paused.")
    elif args.control: control_once()
    elif args.stop or args.rollback: emergency_cli("rollback" if args.rollback else "stop")
    else: once()

