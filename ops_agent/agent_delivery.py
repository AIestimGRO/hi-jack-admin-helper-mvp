"""Single-attempt delivery for confirmed typed tool actions.

Claim commits before the Telegram call. Missing receipt is uncertain, not
retryable. Scope, anchor and exact approved body are rechecked at delivery.
"""
import json
import time
import hashlib
import os
from .agent_models import writes_enabled,send_allowed
from .owner_control import permitted_chats,fingerprint

def claim(settings,store,row):
    db=store.conn
    with db:
        # Acquire the SQLite write lock before reading the decision.
        db.execute("UPDATE agent_delivery SET status=status WHERE outgoing_id=?",(row["id"],))
        r=db.execute("""SELECT d.*,s.args,s.tool,s.state AS step_state,m.actor,m.status AS mission_state,m.active_step,m.id AS mission_id
            FROM agent_delivery d JOIN agent_steps s ON s.id=d.step_id
            JOIN agent_missions m ON m.id=s.mission_id WHERE d.outgoing_id=?""",(row["id"],)).fetchone()
        if not r:
            db.execute("UPDATE outgoing SET sent_at=CURRENT_TIMESTAMP WHERE id=? AND sent_at IS NULL",(row["id"],))
            return None
        if r["status"]!="pending":
            if r["status"]=="sending":
                db.execute("UPDATE agent_delivery SET status='uncertain' WHERE step_id=?",(r["step_id"],))
            db.execute("UPDATE outgoing SET sent_at=CURRENT_TIMESTAMP WHERE id=? AND sent_at IS NULL",(row["id"],))
            return None
        # The worker may have committed the outbox a moment before its receipt.
        if r["mission_state"]=="executing" and r["step_state"]=="running": return None
        a=json.loads(r["args"])
        c=row["target_chat_id"]
        permitted_write=send_allowed(settings,c) if r["tool"]=="send_chat" else (writes_enabled() or (r["tool"]=="supply_draft_send" and os.getenv("HJOPS_AGENT_LOCAL_WRITE_ENABLED")=="true" and os.getenv("HJOPS_FILES_ENABLED")=="true" and c==settings.owner_user_id))
        ok=(permitted_write and settings.sending_enabled and r["actor"]==settings.owner_user_id
            and r["tool"] in ("send_chat","artifact_send","supply_draft_send") and r["step_state"]=="waiting_delivery"
            and r["mission_state"]=="waiting_delivery" and r["active_step"]==r["step_id"]
            and row["event_key"]==f"agent-send:{r['step_id']}" and (c in permitted_chats(settings) or (r["tool"] in ("artifact_send","supply_draft_send") and c==settings.owner_user_id))
            and c not in settings.comments_chat_ids and c not in settings.channel_chat_ids
            and (str(c)==a.get("chat") or (r["tool"] in ("artifact_send","supply_draft_send") and a.get("chat")=="owner" and c==settings.owner_user_id))
            and row["text"]==a.get("caption" if r["tool"] in ("artifact_send","supply_draft_send") else "text") and row["reply_message_id"]==a.get("reply_to")
            and row["reply_markup_json"] is None)
        if ok:
            p=db.execute("SELECT actor,digest,created FROM agent_step_approvals WHERE step_id=?",(r["step_id"],)).fetchone()
            payload={"tool":r["tool"],"args":r["args"],"mission":r["mission_id"]}
            digest=hashlib.sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
            ok=bool(p and p["actor"]==r["actor"] and p["digest"]==digest and time.time()-p["created"]<=900)
        if ok and r["tool"] in ("artifact_send","supply_draft_send"):
            x=db.execute("SELECT * FROM agent_artifacts WHERE id=? AND mission_id=? AND actor=?",(a.get("artifact_id"),r["mission_id"],r["actor"])).fetchone()
            ok=bool(os.getenv("HJOPS_FILES_ENABLED")=="true" and x and time.time()-x["created"]<=86400 and x["sha"]==a.get("sha")==r["anchor_hash"] and hashlib.sha256(x["data"]).hexdigest()==x["sha"])
        if ok and row["reply_message_id"] is not None:
            anchor=db.execute("SELECT body FROM observations WHERE chat_id=? AND message_id=? AND first_seen>=datetime('now','-7 days')",(c,row["reply_message_id"])).fetchone()
            ok=anchor is not None and fingerprint(anchor[0])==r["anchor_hash"]
        if not ok:
            db.execute("UPDATE agent_delivery SET status='failed' WHERE step_id=?",(r["step_id"],))
            db.execute("UPDATE outgoing SET sent_at=CURRENT_TIMESTAMP WHERE id=? AND sent_at IS NULL",(row["id"],))
            return None
        db.execute("UPDATE agent_delivery SET status='sending',claimed=? WHERE step_id=?",(time.time(),r["step_id"]))
        return r["step_id"]

def finish(store,row,step_id,message_id=None,*,definite_failure=False):
    with store.conn:
        status="delivered" if type(message_id) is int and message_id>0 else "failed" if definite_failure else "uncertain"
        changed=store.conn.execute("UPDATE agent_delivery SET status=?,message_id=? WHERE step_id=? AND status='sending'",(status,message_id if status=="delivered" else None,step_id)).rowcount
        if changed:
            store.conn.execute("UPDATE outgoing SET sent_at=CURRENT_TIMESTAMP,sent_message_id=? WHERE id=?",(message_id if status=="delivered" else None,row["id"]))

def document(store,step_id):
    r=store.conn.execute("SELECT tool,args,mission_id FROM agent_steps WHERE id=?",(step_id,)).fetchone()
    if r["tool"] not in ("artifact_send","supply_draft_send"):return None
    a=json.loads(r["args"])
    x=store.conn.execute("SELECT * FROM agent_artifacts WHERE id=? AND mission_id=?",(a["artifact_id"],r["mission_id"])).fetchone()
    from .filedesk import OUTPUTS,MIMES,suffix,MAX_FILE
    if not x or suffix(x["name"]) not in OUTPUTS or x["mime"]!=MIMES[suffix(x["name"])] or not 0<len(x["data"])<=MAX_FILE or hashlib.sha256(x["data"]).hexdigest()!=a["sha"]:raise ValueError("artifact integrity")
    return x
