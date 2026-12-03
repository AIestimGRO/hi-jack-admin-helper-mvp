"""Poller-owned gateway to existing developer spool. No new credentials for
mission worker. Durable intent, exact approval, and fail-closed reconciliation."""
import json
import time
from . import agent_models
from .developer import job_path,load,enabled

def tick(agent):
    if not agent_models.enabled() or not agent.settings.sending_enabled:return
    desk=agent.missions;db=desk.db;developer=agent.developer
    rows=db.execute("""SELECT b.*,s.args,s.mission_id,s.state AS step_state,m.actor,m.status AS mission_status
        FROM agent_dev_bridge b JOIN agent_steps s ON b.step_id=s.id JOIN agent_missions m ON m.id=s.mission_id
        WHERE b.status IN ('pending','dispatching','submitted') ORDER BY b.step_id LIMIT 8""").fetchall()
    for row in rows:
        try:
            if row["actor"]!=agent.settings.owner_user_id or row["step_state"]!="waiting_developer" or row["mission_status"]!="waiting_developer":
                if row["step_state"]=="running" and row["mission_status"]=="executing":continue
                with db:db.execute("UPDATE agent_dev_bridge SET status='uncertain' WHERE step_id=?",(row["step_id"],))
                continue
            uid=row["request_id"];status=row["status"]
            if status=="pending":
                step=db.execute("SELECT * FROM agent_steps WHERE id=?",(row["step_id"],)).fetchone()
                approval=db.execute("SELECT * FROM agent_step_approvals WHERE step_id=?",(row["step_id"],)).fetchone()
                m=desk.row(row["mission_id"])
                if (not enabled() or not agent_models.writes_enabled() or not approval or approval["actor"]!=row["actor"]
                    or time.time()-approval["created"]>900 or approval["digest"]!=desk.approval_digest(m,step)
                    or json.loads(row["args"])["specification"]!=row["specification"]):
                    with db:db.execute("UPDATE agent_dev_bridge SET status='failed' WHERE step_id=?",(row["step_id"],))
                    continue
                with db:db.execute("UPDATE agent_dev_bridge SET status='dispatching' WHERE step_id=?",(row["step_id"],))
                msg={"chat":{"type":"private","id":row["actor"]},"from":{"id":row["actor"]},"text":"/dev "+row["specification"]}
                with db:
                    answer=developer.command(msg["text"],uid,message=msg)
                    recorded=db.execute("SELECT kind FROM dev_requests WHERE id=?",(uid,)).fetchone()
                    db.execute("UPDATE agent_dev_bridge SET status=?,receipt=?,updated=? WHERE step_id=?",
                        ("submitted" if recorded and recorded[0]=="proposal" else "failed",json.dumps({"message":answer},ensure_ascii=False),time.time(),row["step_id"]))
            elif status=="dispatching":
                # Never re-submit an uncertain spool write.
                recorded=db.execute("SELECT kind FROM dev_requests WHERE id=?",(uid,)).fetchone()
                with db:db.execute("UPDATE agent_dev_bridge SET status=? WHERE step_id=?",("submitted" if recorded and recorded[0]=="proposal" else "uncertain",row["step_id"]))
            else:
                try:v=load(job_path(developer.root,"results",uid))
                except FileNotFoundError:continue
                if v.get("id")!=uid:raise ValueError("wrong developer receipt")
                from .developer import active_epoch
                status="ready" if v.get("status")=="ready" and active_epoch(developer.root,v.get("epoch",0)) else "failed"
                with db:db.execute("UPDATE agent_dev_bridge SET status=?,receipt=?,updated=? WHERE step_id=?",(status,json.dumps({"status":v.get("status"),"id":uid}),time.time(),row["step_id"]))
        except Exception:
            with db:db.execute("UPDATE agent_dev_bridge SET status='uncertain',updated=? WHERE step_id=?",(time.time(),row["step_id"]))
