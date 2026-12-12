"""Private, revision-bound proposals. A proposal is not an approval or a write.

Only a genuine owner Telegram callback on the delivered card can reserve a
calculation. Existing final Excel approval and publication remain separate.
"""
import json
import re
import time
from .. import owner_capabilities
from ..owner_report_context import latest_job
from .rating_worker import enqueue,pending


def ensure_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS jc_order_proposals(
        id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL, owner INTEGER NOT NULL,
        payload TEXT NOT NULL, outgoing_id INTEGER, status TEXT NOT NULL,
        created REAL NOT NULL)""")


def offer(desk,i,p,choice):
    """Offer the candidate pair; does not change the calculation or approval."""
    if not choice or choice["mode"] not in {"rank_after","rank_swap","finish_after"}:
        return None
    ensure_schema(desk.db)
    current=latest_job(desk.db,p["tid"])
    if not current or current[0]["id"]!=i or current[1]!=p or pending(desk.db,i):
        return None
    if current[0]["state"] not in {"verified","owner","blocked","rejected","approved_read_only"}:
        return None
    snapshot={"tid":p["tid"],"revision":p["revision"],"artifact":p["artifact"],"file_hash":p["file_hash"],
              "raw_hash":p["raw_events_hash"],"prior_state":current[0]["state"],
              "moved":choice["moved"],"anchor":choice["anchor"],"mode":choice["mode"]}
    if not all(re.fullmatch(r"id:[1-9]\d{0,12}",snapshot[k]) for k in ("moved","anchor")):
        return None
    encoded=json.dumps(snapshot,sort_keys=True)
    prior=desk.db.execute("SELECT id FROM jc_order_proposals WHERE job_id=? AND owner=? AND payload=? AND status='offered' AND created>=?",(i,desk.s.owner_user_id,encoded,time.time()-86400)).fetchone()
    if prior:
        return prior[0]
    pid=desk.db.execute("INSERT INTO jc_order_proposals(job_id,owner,payload,status,created) VALUES(?,?,?,'offered',?)",(i,desk.s.owner_user_id,encoded,time.time())).lastrowid
    text=f"Турнир #{p['tid']}, версия {p['revision']}.\n"+choice["description"]+"\nПодтверди найденных игроков и порядок. Джек подготовит Excel; опубликованные очки пока не изменятся."
    oid=desk.queue(f"order-proposal:{pid}",desk.s.owner_user_id,text,[("Да, пересчитать",f"jc:order-confirm:{pid}"),("Отмена",f"jc:order-cancel:{pid}")])
    desk.db.execute("UPDATE jc_order_proposals SET outgoing_id=? WHERE id=?",(oid,pid))
    return pid


def handle(desk,update,cb):
    m=re.fullmatch(r"jc:order-(confirm|cancel):([1-9]\d{0,12})",str(cb.get("data","")))
    if not m:
        return False
    msg=cb.get("message") or {}
    envelope={"from":cb.get("from"),"chat":msg.get("chat")}
    if not desk.cfg or not owner_capabilities.authenticated(desk.s,envelope):
        return True
    ensure_schema(desk.db)
    actor=desk.s.owner_user_id
    row=desk.db.execute("SELECT * FROM jc_order_proposals WHERE id=? AND owner=?",(int(m[2]),actor)).fetchone()
    if not row or row["status"]!="offered":
        return True
    anchor=desk.db.execute("SELECT * FROM outgoing WHERE id=? AND target_chat_id=? AND sent_message_id=? AND sent_at IS NOT NULL",(row["outgoing_id"],actor,msg.get("message_id"))).fetchone()
    if not anchor or anchor["event_key"]!=f"jc:order-proposal:{row['id']}" or cb["data"] not in [x.get("callback_data") for line in json.loads(anchor["reply_markup_json"] or "{}").get("inline_keyboard",[]) for x in line]:
        return True
    if not desk.store.record_update(update):
        return True
    if m[1]=="cancel":
        desk.db.execute("UPDATE jc_order_proposals SET status='cancelled' WHERE id=?",(row["id"],))
        return True
    try:
        req=json.loads(row["payload"])
        current=latest_job(desk.db,req["tid"])
        if not current or current[0]["id"]!=row["job_id"] or current[0]["state"]!=req["prior_state"] or time.time()-row["created"]>86400:
            raise ValueError("stale proposal")
        job,p=current
        if any(p.get(k)!=req[k] for k in ("revision","artifact","file_hash")) or p.get("raw_events_hash")!=req["raw_hash"] or pending(desk.db,job["id"]):
            raise ValueError("stale calculation")
        request={k:req[k] for k in ("moved","anchor","mode","prior_state","artifact","file_hash","revision","raw_hash")}
        request["natural"]=False
        if not enqueue(desk,job["id"],dict(p,finish_recalc=request),actor,"prepare",tables=p["tables"]):
            raise ValueError("worker busy")
        desk.audit(job["id"],actor,"finish_order_identity_confirmed")
        desk.db.execute("UPDATE jc_order_proposals SET status='accepted' WHERE id=?",(row["id"],))
    except (ValueError,KeyError,TypeError):
        desk.db.execute("UPDATE jc_order_proposals SET status='stale' WHERE id=?",(row["id"],))
        desk.queue(f"order-proposal-stale:{row['id']}",actor,"Предложение устарело или расчёт уже выполняется. Опубликованные очки не изменены.")
    return True
