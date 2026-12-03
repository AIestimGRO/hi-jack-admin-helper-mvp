"""Local health telemetry. No secrets, message contents or customer identifiers."""
import json
import os
import socket
import sqlite3
import time
from pathlib import Path

def ensure_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS foundation_health(
       component TEXT PRIMARY KEY, phase TEXT NOT NULL, updated REAL NOT NULL)""")

def pulse(db,component,phase):
    with db:
        ensure_schema(db)
        db.execute("INSERT OR REPLACE INTO foundation_health VALUES(?,?,?)",(component,phase,time.time()))
    notify_systemd("WATCHDOG=1")

def notify_systemd(message):
    target=os.getenv("NOTIFY_SOCKET")
    if not target: return
    if target.startswith("@"): target="\0"+target[1:]
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.1);sock.connect(target);sock.sendall(message.encode())
    except OSError:
        pass

def snapshot(db,now=None):
    now=time.time() if now is None else now
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    result={"components":{},"queues":{}}
    def add(name,phase,stamp):
        age=max(0,int(now-stamp))
        result["components"][name]={"phase":phase,"age_seconds":age}
    if "foundation_health" in tables:
        for name,phase,stamp in db.execute("SELECT component,phase,updated FROM foundation_health"):
            add(name,phase,stamp)
    if "owner_cross_health" in tables:
        for stamp, in db.execute("SELECT updated FROM owner_cross_health WHERE id=1"): add("owner_control","worker",stamp)
    if "jc_rating_worker_health" in tables:
        for stamp,phase in db.execute("SELECT updated,state FROM jc_rating_worker_health WHERE id=1"): add("rating",phase,stamp)
    for table in ("jc_rating_work","owner_cross_jobs","owner_intents","agent_missions","agent_steps","agent_delivery","jc_jobs"):
        if table in tables:
            col="state" if table in ("jc_jobs","agent_steps") else "status"
            result["queues"][table]={k:n for k,n in db.execute(f"SELECT {col},COUNT(*) FROM {table} GROUP BY {col}")}
    if "outgoing" in tables:
        result["queues"]["outbox"]={"pending":db.execute("SELECT COUNT(*) FROM outgoing WHERE sent_at IS NULL").fetchone()[0]}
    if "delivery_failures" in tables:
        result["queues"]["delivery_failures"]={str(k):n for k,n in db.execute("SELECT terminal,COUNT(*) FROM delivery_failures GROUP BY terminal")}
    return result

def render(db):
    data=snapshot(db)
    lines=["JACK — локальная диагностика"]
    lines.extend(f"{k}: {v['phase']}, последнее событие {v['age_seconds']} сек назад" for k,v in data["components"].items())
    lines.extend(f"{k}: "+", ".join(f"{a}={n}" for a,n in v.items()) for k,v in data["queues"].items())
    return "\n".join(lines)

def main():
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--db",default=os.getenv("HJOPS_DATABASE_PATH","data/hj-ops-agent.sqlite"))
    parser.add_argument("--max-poller-age",type=int,default=900)
    args=parser.parse_args()
    path=Path(args.db).resolve()
    with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2) as db:
        data=snapshot(db)
    print(json.dumps(data,ensure_ascii=False,indent=2))
    age=data["components"].get("poller",{}).get("age_seconds")
    if age is None or age>args.max_poller_age: raise SystemExit(2)

if __name__=="__main__": main()
