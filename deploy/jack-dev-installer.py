#!/usr/bin/python3
"""Root-owned installer. It does NOT import or execute the candidate as root.
Only a CI-passed, owner-approved PR merge with an exact tree can be installed.
The runtime service itself always runs as hjops.
"""
import contextlib
import fcntl
import json
import os
import re
import stat
import subprocess
import time
import urllib.request
from pathlib import Path

REPO=Path("/opt/hi-jack-ops-agent-test")
SPOOL=Path("/var/lib/hi-jack-ops-developer")
DATA=Path("/var/lib/hi-jack-ops-agent-test")
ORIGIN="https://github.com/AIestimGRO/hi-jack-admin-helper-mvp.git"
BASE="feature/hj-ops-r40-jackclub-reliability"
API="https://api.github.com/repos/AIestimGRO/hi-jack-admin-helper-mvp"
WORKFLOW=".github/workflows/hi-jack-ops-regression.yml"
SERVICE="hi-jack-ops-agent-test.service"
ALLOWED={f"ops_agent/{x}.py" for x in "ai dialogue filedesk iiko_analytics iiko_bridge manager memory_v2 report_profiles writing".split()}
SHA=re.compile(r"[0-9a-f]{40}")
ENV={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","HOME":"/nonexistent","LANG":"C.UTF-8","GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":"/dev/null","GIT_TERMINAL_PROMPT":"0","PYTHONDONTWRITEBYTECODE":"1"}
class InstallError(RuntimeError): pass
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
def api(path):
    req=urllib.request.Request(API+path,headers={"Accept":"application/vnd.github+json","User-Agent":"JACK-pinned-installer"})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=30) as f:
            raw=f.read(4*1024*1024+1)
        if len(raw)>4*1024*1024: raise ValueError()
        return json.loads(raw)
    except (OSError,ValueError): raise InstallError("Не удалось независимо подтвердить GitHub и CI.") from None
def validate_request(job,n):
    if not isinstance(job,dict) or job.get("id")!=n or any(type(job.get(k)) is not int or not 0<job[k]<2**63 for k in ("pr","run")):
        raise InstallError("Некорректный запрос установки.")
    if any(not isinstance(job.get(k),str) or not SHA.fullmatch(job[k]) for k in ("base","head","merged")):
        raise InstallError("Некорректные SHA.")
def validate_remote(job):
    pr=api(f"/pulls/{job['pr']}")
    if not pr.get("merged") or pr.get("merge_commit_sha")!=job["merged"] or pr.get("head",{}).get("sha")!=job["head"] or pr.get("base",{}).get("ref")!=BASE:
        raise InstallError("GitHub не подтверждает согласованное слияние.")
    run=api(f"/actions/runs/{job['run']}")
    if (run.get("event")!="pull_request" or run.get("head_sha")!=job["head"] or run.get("status")!="completed" or run.get("conclusion")!="success"
        or run.get("path","").split("@")[0]!=WORKFLOW or not any(p.get("number")==job["pr"] and p.get("base",{}).get("sha")==job["base"] and p.get("head",{}).get("sha")==job["head"] for p in run.get("pull_requests",[]))):
        raise InstallError("Нет успешного профильного CI именно для согласованного коммита и базы.")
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
def healthy(since):
    end=time.monotonic()+180
    while time.monotonic()<end:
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
def install(job):
    validate_remote(job)
    if git("remote","get-url","origin") not in (ORIGIN,ORIGIN[:-4],"git@github.com:AIestimGRO/hi-jack-admin-helper-mvp.git"):
        raise InstallError("Неожиданный origin.")
    if git("status","--porcelain","--untracked-files=no"): raise InstallError("В рабочей копии есть локальные изменения.")
    previous=git("rev-parse","HEAD")
    if previous==job["merged"]:
        # Recover an interrupted installation only if the bot is actually alive.
        if healthy(time.time()-300): return "Эта версия уже установлена, рабочий цикл Telegram подтверждён."
        validate_diff(job)
        system("stop",SERVICE)
        git("reset","--hard",job["base"])
        since=time.time();system("start",SERVICE)
        ok=healthy(since)
        raise InstallError("Незавершённая установка отменена. "+("Предыдущий код восстановлен." if ok else "Нужна ручная проверка отката."))
    if previous!=job["base"]: raise InstallError("Рабочая версия не совпадает с утверждённой базой. Нужна ручная сверка.")
    git("fetch","--no-tags",ORIGIN,"refs/heads/"+BASE)
    if git("rev-parse","FETCH_HEAD")!=job["merged"]: raise InstallError("Базовая ветка сдвинулась после слияния.")
    validate_diff(job)
    stopped=False
    try:
        stopped=True;system("stop",SERVICE)
        saved=backup()
        git("merge","--ff-only",job["merged"])
        since=time.time();system("start",SERVICE)
        if not healthy(since): raise InstallError("Новый процесс не подтвердил успешный цикл Telegram.")
    except Exception as exc:
        ok=True
        try:
            if stopped:
                system("stop",SERVICE)
                if git("rev-parse","HEAD")!=previous: git("reset","--hard",previous)
                since=time.time();system("start",SERVICE)
                ok=healthy(since)
        except Exception: ok=False
        raise InstallError(f"Установка не прошла: {exc if isinstance(exc,InstallError) else type(exc).__name__}. "+("Предыдущий код восстановлен и бот ответил." if ok else "Нужна ручная проверка отката.")+" База автоматически не перезаписывалась.") from None
    return f"Установлено {job['merged'][:12]}. Бот подтвердил рабочий цикл Telegram. Резервная копия SQLite: {Path(saved).name}."
def once():
    if os.geteuid()!=0: raise SystemExit("installer requires root")
    os.umask(0o022)
    with open("/run/lock/hjops-dev-installer.lock","a") as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return
        reqfd=safe_dir(SPOOL/"install_requests",writable=True)
        resfd=safe_dir(SPOOL/"install_results")
        try:
            existing=set(os.listdir(resfd))
            for name in sorted(os.listdir(reqfd)):
                if not re.fullmatch(r"[1-9]\d{0,17}\.json",name) or name in existing: continue
                n=int(name[:-5]);job={}
                try:
                    job=read_json(reqfd,name);validate_request(job,n)
                    message=install(job);ok=True
                except Exception as exc:
                    message=str(exc) if isinstance(exc,InstallError) else "Ошибка отдельной службы установки: "+type(exc).__name__
                    ok=False
                merged=job.get("merged","") if isinstance(job,dict) else ""
                write_result(resfd,name,{"id":n,"merged":merged if isinstance(merged,str) and SHA.fullmatch(merged) else "","ok":ok,"message":message})
                break
        finally: os.close(reqfd);os.close(resfd)
if __name__=="__main__": once()
