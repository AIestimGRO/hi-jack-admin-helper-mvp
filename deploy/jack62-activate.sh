#!/usr/bin/env bash
# JACK 6.2: activate deterministic workflows and dedicated production schedule permission.
# Run a root-owned reviewed copy AFTER fetch, with an exact verified SHA.
set -Eeuo pipefail
trap 'echo "Preflight/rehearsal failed at installer line $LINENO (exit $?)" >&2' ERR
umask 022
APP=/opt/hi-jack-ops-agent-test
DATA=/var/lib/hi-jack-ops-agent-test
SERVICE=hi-jack-ops-agent-test.service
ENVFILE=/etc/hi-jack-ops-jack6.env
WORKERENV=/etc/hi-jack-ops-agent-worker.env
[[ -f "$WORKERENV" && ! -L "$WORKERENV" && $(stat -c %u "$WORKERENV") == 0 ]]
[[ -f "$ENVFILE" && ! -L "$ENVFILE" && $(stat -c %u "$ENVFILE") == 0 ]] || { echo "Stop: missing or non-root shared JACK6 environment file: $ENVFILE" >&2; exit 1; }
TARGET="$1"
[[ $EUID -eq 0 && $TARGET =~ ^[0-9a-f]{40}$ ]]
cd "$APP"
exec 9>/run/lock/hjops-dev-installer.lock
flock -n 9
[[ -z $(git status --porcelain --untracked-files=no) ]]
git cat-file -e "$TARGET^{commit}"
git merge-base --is-ancestor HEAD "$TARGET"
PREVIOUS=$(git rev-parse HEAD)
[[ $PREVIOUS != "$TARGET" ]] || { echo "Already at reviewed commit; no code change"; exit 0; }
for name in "$SERVICE" hjops-owner-worker.service hjops-rating-worker.service hjops-agent-worker.service; do
  systemctl is-active --quiet "$name" || { echo "Stop: inactive service $name" >&2; exit 1; }
  [[ $(systemctl show "$name" -p User --value) == hjops ]] || { echo "Stop: wrong service user $name" >&2; exit 1; }
  FILES=$(systemctl show "$name" -p EnvironmentFiles --value)
  grep -Fq "$ENVFILE " <<<"$FILES" || { echo "Stop: $name does not load shared JACK6 environment $ENVFILE" >&2; exit 1; }
  if [[ "$name" == hjops-agent-worker.service ]]; then
    grep -Fq "$WORKERENV " <<<"$FILES" || { echo "Stop: missing mission-worker environment"; exit 1; }
  fi
  pid=$(systemctl show "$name" -p MainPID --value)
  python3 - "$pid" "$name" <<'PY'
import sys
from pathlib import Path
e=dict(x.decode().split("=",1) for x in Path(f"/proc/{sys.argv[1]}/environ").read_bytes().split(b"\0") if b"=" in x)
for key in ("HJOPS_AGENT_WRITE_ENABLED","HJOPS_AGENT_SCHEDULE_WRITE_ENABLED","HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED","HJOPS_JACKCLUB_STAGE_WRITE_ENABLED"):
    if e.get(key)=="true":raise SystemExit("Stop: unexpected write permission: "+sys.argv[2]+" "+key)
print("Preflight OK:",sys.argv[2])
PY
done
PID=$(systemctl show "$SERVICE" -p MainPID --value)
[[ $PID -gt 1 ]]
[[ $(systemctl show "$SERVICE" -p User --value) == hjops ]]
python3 - "$PID" "$DATA" <<'PY'
import os,sys,sqlite3
from pathlib import Path
from contextlib import closing
p=Path("/proc")/sys.argv[1]/"environ"
e=dict(x.decode().split("=",1) for x in p.read_bytes().split(b"\0") if b"=" in x)
if e.get("HJOPS_AGENT_ENABLED")!="true" or e.get("HJOPS_API_BUDGET_ENABLED")!="true" or e.get("HJOPS_API_DAILY_USD")!="1":raise SystemExit("Stop: expected active JACK6 $1 configuration")
for key in ("HJOPS_AGENT_WRITE_ENABLED","HJOPS_AGENT_SCHEDULE_WRITE_ENABLED","HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED","HJOPS_JACKCLUB_STAGE_WRITE_ENABLED"):
    if e.get(key)=="true":raise SystemExit("Stop: unexpected write capability: "+key)
root=Path(sys.argv[2]).resolve()
for k in ("HJOPS_DATABASE_PATH","HJOPS_JACKCLUB_ARCHIVE_DIR"):
    v=e.get(k)
    if v and not Path(v).resolve().is_relative_to(root):raise SystemExit("Unexpected path: "+k)
db=Path(e["HJOPS_DATABASE_PATH"]).resolve()
if db!=root/"ops.sqlite" or not db.is_file():raise SystemExit("Unexpected or missing OPS database")
with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True,timeout=5)) as conn:
    tables={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table,field,states in (
      ("jc_rating_work","status",("running",)),
      ("owner_cross_jobs","status",("running","working")),
      ("agent_missions","status",("route","plan","execute","executing","thinking","waiting_delivery","waiting_schedule","waiting_domain","waiting_developer","wait_approval","wait_model","wait_question"))):
        if table in tables and conn.execute(f"SELECT 1 FROM {table} WHERE {field} IN ("+",".join("?" for _ in states)+") LIMIT 1",states).fetchone():
            raise SystemExit("Stop: active operation: "+table)
PY
for name in hi-jack-ops-updater.service hi-jack-ops-dev-installer.service hi-jack-ops-developer.service; do
  if systemctl is-active --quiet "$name"; then echo "Stop: $name active"; exit 1; fi
done
echo "=== AUTHENTICATED MINI APP PREVIEW (NO WRITE) ==="
read -r -s -p "Paste the private R5.0 schedule token from Mini App VPS: " TOKEN
echo
[[ "$TOKEN" =~ ^[0-9a-f]{64}$ ]] || { echo "Invalid token format"; exit 1; }
SECRET=$(mktemp /root/.jack62-token-XXXXXX)
chmod 0600 "$SECRET"
printf '%s\n' "$TOKEN" > "$SECRET"
unset TOKEN
cleanup_secret() { rm -f -- "$SECRET"; }
trap cleanup_secret EXIT
APID=$(systemctl show hjops-agent-worker.service -p MainPID --value)
"$APP/.venv/bin/python" - "$APID" "$SECRET" <<'PY'
import os,sys,json,hashlib
from pathlib import Path
from datetime import datetime,timedelta
from ops_agent.jackclub.transport import clients,history,schedule_writer
from ops_agent.jackclub.schedule import ScheduleItem,prepare
from ops_agent.jackclub.engine import MSK
env=dict(x.decode().split("=",1) for x in Path(f"/proc/{sys.argv[1]}/environ").read_bytes().split(b"\0") if b"=" in x)
os.environ.clear();os.environ.update(env)
os.environ.update(HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED="true",
    HJOPS_JACKCLUB_SCHEDULE_WRITE_TOKEN=Path(sys.argv[2]).read_text().strip(),
    HJOPS_CIRCUIT_BREAKER_ENABLED="false",HJOPS_FOUNDATION_ENABLED="false")
read,_=clients()
writer=schedule_writer()
rows=history(read)
aliases=json.loads(os.getenv("HJOPS_JACKCLUB_ALIASES","{}"))
now=datetime.now(MSK)
candidate=None
for offset in range(2,31):
    day=now.date()+timedelta(days=offset)
    for row in sorted(rows,key=lambda x:x["started_at"],reverse=True):
        if row["started_at"]>=now:continue
        d=prepare([ScheduleItem(day,row["title"])],rows,aliases)[0]
        if d["status"]=="draft":
            candidate=d;break
    if candidate:break
if not candidate:raise SystemExit("No safe existing tournament template for read-only preview")
req={"source_id":candidate["source_id"],"started_at":candidate["started_at"],"overrides":{}}
p=writer.post("/schedule/preview/",req)
d=p["draft"]
expected={**candidate["fields"],"rating_month":None}
assert p.get("production") is True and p.get("dispatcher_ready") is True
assert d["source_id"]==req["source_id"] and d["started_at"]==req["started_at"]
assert all(d["fields"].get(k)==v for k,v in expected.items())
assert hashlib.sha256(json.dumps(d,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()==p["preview_hash"]
print("Mini App production preview verified; no publish request sent.")
PY
STAMP=$(date +%Y%m%d-%H%M%S)
BACKUP=/root/hjops-backups/pre-jack62-$STAMP
CHECK=/opt/hjops-jack62-check-$STAMP
install -d -m 0700 "$BACKUP"
cp -a -- "$ENVFILE" "$BACKUP/runtime.env"
cp -a -- "$WORKERENV" "$BACKUP/worker.env"
printf '%s\n' "$PREVIOUS" > "$BACKUP/previous-revision"
printf '%s\n' "$TARGET" > "$BACKUP/target-revision"
NAMES=("$SERVICE")
for name in hjops-owner-worker.service hjops-rating-worker.service hjops-agent-worker.service; do
  if systemctl is-active --quiet "$name"; then NAMES+=("$name"); fi
done
printf '%s\n' "${NAMES[@]}" > "$BACKUP/runtime-services"
TIMERS=()
for name in hi-jack-ops-updater.timer hi-jack-ops-developer.timer hi-jack-ops-dev-installer.timer; do
  if systemctl is-active --quiet "$name"; then TIMERS+=("$name"); fi
done
printf '%s\n' "${TIMERS[@]}" > "$BACKUP/previous-timers"
# Rehearse as service user, without live credentials.
RUNUSER=$(command -v runuser || true)
[[ -n "$RUNUSER" ]] || RUNUSER=/usr/sbin/runuser
[[ -x "$RUNUSER" ]]
git worktree add --detach "$CHECK" "$TARGET"
cleanup_check() { git -C "$APP" worktree remove --force "$CHECK" >/dev/null 2>&1 || true; }
trap 'cleanup_check; cleanup_secret' EXIT
(
  cd "$CHECK"
  "$RUNUSER" -u hjops -- env -i PATH=/usr/bin:/bin HOME=/tmp PYTHONDONTWRITEBYTECODE=1 HJOPS_IIKO_ENABLED=false HJOPS_SENDING_ENABLED=false \
    "$APP/.venv/bin/python" -m pytest -q -p no:cacheprovider tests/test_ops_*.py
  "$RUNUSER" -u hjops -- env -i PATH=/usr/bin:/bin HOME=/tmp PYTHONDONTWRITEBYTECODE=1 HJOPS_SENDING_ENABLED=false \
    "$APP/.venv/bin/python" -m pytest -q -p no:cacheprovider --noconftest tests/test_jackclub*.py
)
cleanup_check
trap cleanup_secret EXIT
STOPPED=0
ENV_CHANGED=0
rollback() {
  local rc=$?
  echo "Installation failed (exit $rc); backup: $BACKUP" >&2
  trap - ERR
  if [[ $STOPPED -eq 1 ]]; then
    echo "Release failed; attempting code rollback, NOT database restore" >&2
    set +e
    for ((i=${#NAMES[@]}-1;i>=0;i--)); do systemctl stop "${NAMES[i]}"; done
    cd "$APP"
    if [[ $ENV_CHANGED -eq 1 ]]; then
      for pair in "runtime.env:$ENVFILE" "worker.env:$WORKERENV"; do
        src="$BACKUP/${pair%%:*}"; dst="${pair#*:}"
        RESTORE=$(mktemp /etc/.jack62-restore-XXXXXX) || exit "$rc"
        if ! cp -a -- "$src" "$RESTORE" || ! mv -fT -- "$RESTORE" "$dst"; then
          echo "CRITICAL: environment restore failed; services left stopped; backup $BACKUP" >&2
          exit "$rc"
        fi
      done
    fi
    git -c core.hooksPath=/dev/null checkout --detach "$PREVIOUS" || { echo "CRITICAL: checkout rollback failed; services left stopped" >&2; exit "$rc"; }
    for name in "${NAMES[@]}"; do systemctl start "$name"; done
    for name in "${NAMES[@]}"; do systemctl is-active "$name"; done
    echo "Developer/updater timers remain stopped; review $BACKUP" >&2
  fi
  exit "$rc"
}
trap rollback ERR
for name in "${TIMERS[@]}"; do systemctl stop "$name"; done
# Recheck after timers are paused to avoid a code switch during development.
for name in hi-jack-ops-updater.service hi-jack-ops-dev-installer.service hi-jack-ops-developer.service; do
  if systemctl is-active --quiet "$name"; then echo "Stop: $name active"; exit 1; fi
done
cmp -s "$ENVFILE" "$BACKUP/runtime.env"
cmp -s "$WORKERENV" "$BACKUP/worker.env"
STOPPED=1
for ((i=${#NAMES[@]}-1;i>=0;i--)); do systemctl stop "${NAMES[i]}"; done
# After stopping, refuse switching code if a mission appeared during rehearsal.
python3 - "$DATA/ops.sqlite" <<'PY'
import sqlite3,sys
with sqlite3.connect(sys.argv[1]) as db:
    for table,field,states in (("agent_missions","status",("route","plan","execute","executing","thinking","waiting_delivery","waiting_schedule","waiting_domain","waiting_developer","wait_approval","wait_model","wait_question")),("jc_rating_work","status",("running",)),("owner_cross_jobs","status",("running","working"))):
        if db.execute(f"SELECT 1 FROM {table} WHERE {field} IN ("+",".join("?" for _ in states)+") LIMIT 1",states).fetchone():raise SystemExit("Stop: active operation: "+table)
PY
# Backup local OPS data including review artifacts. External iiko/JACKSIDE
# caches and Mini App PostgreSQL are NOT part of this snapshot.
python3 - "$DATA" "$BACKUP" <<'PY'
import os,shutil,sqlite3,sys
from pathlib import Path
from contextlib import closing
src=Path(sys.argv[1]).resolve();dst=Path(sys.argv[2])/"data"
for p in src.rglob("*"):
    if not (p.is_symlink() or p.is_file() or p.is_dir()):raise SystemExit("Unexpected special file in data root")
shutil.copytree(src,dst,symlinks=True,ignore=shutil.ignore_patterns("*-wal","*-shm","*.lock"))
for p in src.rglob("*"):
    if p.is_symlink() or not p.is_file():continue
    with p.open("rb") as f:header=f.read(16)
    if header!=b"SQLite format 3\0":continue
    q=dst/p.relative_to(src)
    q.parent.mkdir(parents=True,exist_ok=True)
    q.unlink(missing_ok=True)
    with closing(sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=10)) as a,closing(sqlite3.connect(q)) as b:
        a.backup(b)
        if b.execute("PRAGMA integrity_check").fetchone()[0]!="ok":raise SystemExit("Backup integrity failed")
    os.chmod(q,0o600)
print("Local OPS data backup verified")
PY
git -c core.hooksPath=/dev/null checkout --detach "$TARGET"
ENV_CHANGED=1
python3 - "$ENVFILE" "$WORKERENV" "$BACKUP" "$SECRET" <<'PY'
import os,re,sys,tempfile
from pathlib import Path
shared,worker,backup,secret=map(Path,sys.argv[1:])
token=secret.read_text().strip()
assert re.fullmatch(r"[a-f0-9]{64}",token)
pol={"HJOPS_AGENT_DETERMINISTIC_ENABLED":"true","HJOPS_AGENT_SCHEDULE_WRITE_ENABLED":"true",
     "HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED":"true"}
def update(p,saved,values):
    raw=p.read_bytes()
    if raw!=saved.read_bytes():raise SystemExit("Environment file changed during rehearsal")
    pattern=re.compile(r"^\s*(?:export\s+)?("+"|".join(values)+r")\s*=")
    text="".join(line for line in raw.decode("utf-8").splitlines(keepends=True) if not pattern.match(line))
    if text and not text.endswith("\n"):text+="\n"
    text+="".join(k+"="+v+"\n" for k,v in values.items())
    st=p.stat()
    fd,tmp=tempfile.mkstemp(prefix=".jack62-env-",dir=str(p.parent))
    try:
        with os.fdopen(fd,"wb") as f:
            os.fchown(f.fileno(),st.st_uid,st.st_gid);os.fchmod(f.fileno(),st.st_mode & 0o777)
            f.write(text.encode());f.flush();os.fsync(f.fileno())
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
# The secret is present only in the mission worker's individual environment.
update(worker,backup/"worker.env",{"HJOPS_JACKCLUB_SCHEDULE_WRITE_TOKEN":token})
update(shared,backup/"runtime.env",pol)
PY
echo "Deterministic workflows and dedicated schedule permission enabled"
SINCE=$(date +%s)
for name in "${NAMES[@]}"; do systemctl start "$name"; done
for name in "${NAMES[@]}"; do systemctl is-active --quiet "$name"; done
for name in "${NAMES[@]}"; do
  pid=$(systemctl show "$name" -p MainPID --value)
  python3 - "$pid" "$name" <<'PY'
import sys
from pathlib import Path
e=dict(x.decode().split("=",1) for x in Path(f"/proc/{sys.argv[1]}/environ").read_bytes().split(b"\0") if b"=" in x)
for key in ("HJOPS_AGENT_LOCAL_WRITE_ENABLED","HJOPS_AGENT_AUTO_REASONING","HJOPS_AGENT_REVIEW_ENABLED","HJOPS_AGENT_DETERMINISTIC_ENABLED","HJOPS_AGENT_SCHEDULE_WRITE_ENABLED","HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED"):
    if e.get(key)!="true":raise SystemExit("Flag not active: "+sys.argv[2]+" "+key)
for key in ("HJOPS_AGENT_WRITE_ENABLED","HJOPS_JACKCLUB_STAGE_WRITE_ENABLED"):
    if e.get(key)=="true":raise SystemExit("Unexpected write permission: "+sys.argv[2]+" "+key)
if sys.argv[2]=="hjops-agent-worker.service" and len(e.get("HJOPS_JACKCLUB_SCHEDULE_WRITE_TOKEN",""))!=64:raise SystemExit("Missing dedicated schedule credential")
print("Policy OK:",sys.argv[2])
PY
done
PID=$(systemctl show "$SERVICE" -p MainPID --value)
DB=$(python3 - "$PID" <<'PY'
import sys
from pathlib import Path
e=dict(x.decode().split("=",1) for x in Path(f"/proc/{sys.argv[1]}/environ").read_bytes().split(b"\0") if b"=" in x)
print(e["HJOPS_DATABASE_PATH"])
PY
)
check_health() {
  for name in "${NAMES[@]}"; do systemctl is-active --quiet "$name" || return 1; done
  "$RUNUSER" -u hjops -- "$APP/.venv/bin/python" - "$DB" "$SINCE" "${NAMES[@]}" <<'PY'
import sqlite3,sys,time,json
from pathlib import Path
from contextlib import closing
from ops_agent.foundation_health import snapshot
p=Path(sys.argv[1]).resolve();since=int(sys.argv[2])
with closing(sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
    checks={"hi-jack-ops-agent-test.service":"SELECT updated FROM foundation_health WHERE component='poller' AND phase IN ('idle','getUpdates')",
            "hjops-owner-worker.service":"SELECT updated FROM owner_cross_health WHERE id=1",
            "hjops-rating-worker.service":"SELECT updated FROM jc_rating_worker_health WHERE id=1",
            "hjops-agent-worker.service":"SELECT updated FROM foundation_health WHERE component='agent_runtime' AND phase IN ('ready','idle','working')"}
    for name in sys.argv[3:]:
        r=db.execute(checks[name]).fetchone()
        if not r or not since<=r[0]<=time.time()+5 or time.time()-r[0]>120:raise SystemExit(2)
    print(json.dumps(snapshot(db),ensure_ascii=False))
PY
}
for attempt in $(seq 1 36); do
  if check_health; then break; fi
  sleep 5
done
check_health
STOPPED=0
trap - ERR
echo "=== JACK 6.2 INSTALLED; DETERMINISTIC AND SCOPED SCHEDULE ACTIVE ==="
echo "Shared configuration: $ENVFILE"
git log -1 --oneline
echo "Backup: $BACKUP"
echo "Developer and updater timers intentionally paused until separate acceptance."
