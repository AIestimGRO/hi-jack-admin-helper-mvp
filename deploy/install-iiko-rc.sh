#!/usr/bin/env bash
# Run only AFTER the approved release has been installed by the existing updater.
set -euo pipefail
umask 077
[[ $(id -u) = 0 ]] || { echo "Run as root"; exit 1; }
[[ "${1:-}" = "--activate" ]] || { echo "Explicit --activate required"; exit 1; }
: "${HJOPS_IIKO_ORGANIZATION:?Set organization ID}"
BASE=/opt/hi-jack-ops-agent-test
DIR=/var/lib/hi-jack-ops-iiko-test
DB=$DIR/inventory.sqlite
BOTENV=/etc/hi-jack-ops-agent-test.env
CREDS=/etc/hi-jack-ops-iiko-test.json
cd "$BASE"
[[ $(git branch --show-current) = feature/hj-ops-agent-pilot-20261201 ]]
[[ -z $(git status --porcelain) ]]
[[ -f "$DB" && -f "$CREDS" && -f "$BOTENV" ]]
[[ -f ops_agent/iiko_bridge.py && -f deploy/systemd/hi-jack-ops-iiko-test.timer ]]
"$BASE/.venv/bin/python" -c 'import ops_agent.iiko_bridge, ops_agent.iiko_scheduler, pytest'
if systemctl is-active --quiet hi-jack-ops-iiko-test.timer; then
  echo "Already active; use the normal update procedure"
  exit 1
fi
echo "=== BACKUP ==="
BACKUP=$(mktemp -d /root/hjops-iiko-rc-backup.XXXXXXXX)
cp -p "$BOTENV" "$BACKUP/agent.env"
python3 - "$DB" "$BACKUP/inventory.sqlite" <<'PY'
import sqlite3,sys
with sqlite3.connect(sys.argv[1]) as src, sqlite3.connect(sys.argv[2]) as dst:
    src.backup(dst)
    if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise SystemExit("Backup failed integrity check")
PY
echo "Backup: $BACKUP"
echo "=== SERVICE IDENTITY AND PERMISSIONS ==="
id hjops
chown hjops:hjops "$DIR"
chmod 700 "$DIR"
for f in "$DB" "$DIR/inventory.sync.lock" "$DIR/audit.json" "$DB-wal" "$DB-shm"; do
  if [[ -e "$f" ]]; then
    [[ -f "$f" && ! -L "$f" ]]
    chown hjops:hjops "$f"
    chmod 600 "$f"
  fi
done
# Credentials stay root-only; systemd provides an isolated read-only copy.
chmod 600 "$CREDS"
printf 'HJOPS_IIKO_ORGANIZATION=%s\n' "$HJOPS_IIKO_ORGANIZATION" > /etc/hi-jack-ops-iiko.env
chmod 600 /etc/hi-jack-ops-iiko.env
for unit in hi-jack-ops-iiko-test.service hi-jack-ops-iiko-test.timer hi-jack-ops-iiko-history.service; do
  install -m 0644 "deploy/systemd/$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/hi-jack-ops-iiko-test.service /etc/systemd/system/hi-jack-ops-iiko-test.timer /etc/systemd/system/hi-jack-ops-iiko-history.service
echo "=== LIVE WORKER FIRST RUN ==="
systemctl start hi-jack-ops-iiko-test.service
echo "=== ENABLE BOT BRIDGE ==="
# Select the existing single strategy chat; otherwise fall back to owner DM.
# Never infer a group from unrelated IDs.
python3 - "$BOTENV" "$HJOPS_IIKO_ORGANIZATION" "$DB" <<'PY'
import os, re, sys, tempfile
from pathlib import Path
p, org, db = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
lines = p.read_text().splitlines()
strategy = []
for line in lines:
    if line.startswith("HJOPS_STRATEGY_CHAT_IDS="):
        raw = line.split("=", 1)[1].strip().strip('"').strip("'")
        strategy = [v.strip() for v in raw.split(",") if re.fullmatch(r"-[0-9]+",v.strip())]
target = strategy[0] if len(strategy)==1 else "0"
settings = {
    "HJOPS_IIKO_ENABLED":"true",
    "HJOPS_IIKO_ORGANIZATION":org,
    "HJOPS_IIKO_DATABASE":db,
    "HJOPS_IIKO_AUDIT_CONFIG":str(Path(db).parent/"audit.json"),
    "HJOPS_IIKO_REPORT_CHAT_ID":target,
}
lines = [line for line in lines if line.partition("=")[0].strip() not in settings]
lines += [f"{k}={v}" for k,v in settings.items()]
fd,tmp = tempfile.mkstemp(prefix=".hjops-iiko-", dir=p.parent)
with os.fdopen(fd,"w") as out:
    out.write("\n".join(lines)+"\n")
os.chmod(tmp,0o600)
os.replace(tmp,p)
print("Daily report destination:", "explicit strategy chat" if target!="0" else "owner private chat")
PY
if ! systemctl restart hi-jack-ops-agent-test.service || ! systemctl is-active --quiet hi-jack-ops-agent-test.service; then
  cp -p "$BACKUP/agent.env" "$BOTENV"
  systemctl restart hi-jack-ops-agent-test.service
  echo "Bot env rolled back; timer not enabled"
  exit 1
fi
systemctl enable --now hi-jack-ops-iiko-test.timer
systemctl list-timers hi-jack-ops-iiko-test.timer --no-pager
echo "=== R2.1 IIKO ACTIVATED ==="
