#!/bin/bash
set -euo pipefail
umask 022
cd /opt/hi-jack-ops-agent-test
id hjdev >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin hjdev
install -d -o root -g hjops -m 2750 /var/lib/hi-jack-ops-developer
install -d -o root -g hjops -m 2770 /var/lib/hi-jack-ops-developer{/requests,/results,/lifecycle,/install_requests}
install -d -o hjops -g hjops -m 2750 /var/lib/hi-jack-ops-developer/control
install -d -o root -g hjops -m 2750 /var/lib/hjops-dev-control
install -d -o root -g hjops -m 2750 /var/lib/hi-jack-ops-developer/install_results
install -d -o hjops -g hjops -m 0700 /var/lib/hi-jack-ops-agent-test/dev-backups
install -d -o root -g root -m 0755 /usr/local/lib/hjops-deploy
install -o root -g root -m 0644 deploy/jack-dev-installer.py /usr/local/lib/hjops-deploy/installer.py
install -o root -g root -m 0644 deploy/systemd/hi-jack-ops-dev-installer.service /etc/systemd/system/
install -o root -g root -m 0644 deploy/systemd/hi-jack-ops-dev-installer.timer /etc/systemd/system/
install -o root -g root -m 0644 deploy/systemd/hi-jack-ops-dev-control.{service,timer,path} /etc/systemd/system/
# The original updater targets a superseded branch. Do not run both installers.
if systemctl is-active --quiet hi-jack-ops-updater.service; then
    echo "Old updater is active; installation refused" >&2
    exit 1
fi
if systemctl list-unit-files hi-jack-ops-updater.timer --no-legend | grep -q '^hi-jack-ops-updater.timer'; then
    systemctl disable --now hi-jack-ops-updater.timer
fi
PID="$(systemctl show hi-jack-ops-agent-test.service -p MainPID --value)"
python3 - "$PID" <<'PY'
import os,sys
from pathlib import Path
pid=int(sys.argv[1])
if pid<=0: raise SystemExit("JACK is not running")
values=dict(x.decode().split("=",1) for x in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0") if b"=" in x)
key=values.get("HJOPS_AI_API_KEY") or values.get("OPENAI_API_KEY")
if not key: raise SystemExit("No AI credential in current JACK process")
config={"HJDEV_AI_API_KEY":key,"HJDEV_AI_BASE_URL":values.get("HJOPS_AI_BASE_URL",""),"HJDEV_AI_MODEL":"gpt-6.2-astra","HJDEV_AI_EFFORT":"high"}
path=Path("/etc/hi-jack-ops-developer.env")
# Preserve explicit model/provider configuration on repeat installation.
if not path.exists():
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as f:
        for k,v in config.items():
            if any(c in v for c in "\r\n\0"): raise SystemExit("Invalid AI environment value")
            f.write(k+'="'+v.replace("\\","\\\\").replace('"','\\"')+'"\n')
os.chmod(path,0o600)
PY
install -m 0644 deploy/systemd/hi-jack-ops-developer.service /etc/systemd/system/
install -m 0644 deploy/systemd/hi-jack-ops-developer.timer /etc/systemd/system/
install -d -m 0755 /etc/systemd/system/hi-jack-ops-agent-test.service.d
printf '[Service]\nReadWritePaths=/var/lib/hi-jack-ops-developer\nEnvironment=HJOPS_DEVELOPER_ENABLED=true\nUnsetEnvironment=HJOPS_UPDATES_ENABLED\n' > /etc/systemd/system/hi-jack-ops-agent-test.service.d/93-developer.conf
systemctl daemon-reload
systemctl enable hi-jack-ops-developer.timer
systemctl enable --now hi-jack-ops-dev-installer.timer hi-jack-ops-dev-control.timer hi-jack-ops-dev-control.path
systemctl restart hi-jack-ops-agent-test.service
systemctl is-active --quiet hi-jack-ops-agent-test.service
if python3 - <<'PY'
import json
from pathlib import Path
p=Path("/var/lib/hi-jack-ops-developer/control/state.json")
state=json.loads(p.read_text()) if p.exists() else {"action":"resume","epoch":0}
if state.get("action")!="resume": raise SystemExit(1)
if state.get("epoch")!=0:
    ack=json.loads(Path("/var/lib/hi-jack-ops-developer/install_results/control.json").read_text())
    if ack.get("epoch")!=state["epoch"] or ack.get("action")!="resume" or ack.get("status")!="done": raise SystemExit(1)
PY
then
    systemctl start hi-jack-ops-developer.timer
    systemctl is-active --quiet hi-jack-ops-developer.timer
else
    systemctl stop hi-jack-ops-developer.timer hi-jack-ops-developer.service
    echo "Development remains paused."
fi
systemctl is-active --quiet hi-jack-ops-dev-installer.timer
systemctl is-active --quiet hi-jack-ops-dev-control.timer
systemctl is-active --quiet hi-jack-ops-dev-control.path
echo "=== JACK DEVELOPER READY ==="
