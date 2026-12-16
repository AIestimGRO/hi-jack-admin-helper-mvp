"""Opt-in rating worker. Durable jobs, short DB transactions, no automatic uncertain writes.

The main bot owns Telegram polling and sending. The worker uses the same local
SQLite DB/archive, but does network calculation and publication independently.
One process is enforced with an OS lock. Never start against a different DB.
"""
import json
import logging
import os
import time
from pathlib import Path

log=logging.getLogger(__name__)

def enabled():
    return os.getenv("HJOPS_RATING_WORKER_ENABLED")=="true"

def ensure_schema(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS jc_rating_work(
      id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL, revision INTEGER NOT NULL,
      kind TEXT NOT NULL CHECK(kind IN ('prepare','publish','recheck')),
      actor INTEGER NOT NULL, tables_count INTEGER, snapshot TEXT NOT NULL,
      status TEXT NOT NULL CHECK(status IN ('pending','running','done','failed','uncertain')),
      created REAL NOT NULL, updated REAL NOT NULL, error TEXT);
    CREATE UNIQUE INDEX IF NOT EXISTS jc_rating_active
      ON jc_rating_work(job_id) WHERE status IN ('pending','running');
    CREATE TABLE IF NOT EXISTS jc_rating_worker_health(
      id INTEGER PRIMARY KEY, updated REAL NOT NULL, state TEXT NOT NULL);
    """)

def pending(db,job_id):
    return db.execute("SELECT 1 FROM jc_rating_work WHERE job_id=? AND status IN ('pending','running')",(job_id,)).fetchone() is not None

def enqueue(desk,i,p,actor,kind,*,tables=None):
    """Called within the bot update transaction; reserve before acknowledging."""
    if pending(desk.db,i):
        return False
    if not enabled():
        raise ValueError("Rating worker disabled")
    state=desk.get(i)[1]
    if kind=="prepare":
        session=p.get("session_recalc")
        finish=p.get("finish_recalc")
        allowed=(state=="tables" and not session and not finish) or (
            state=="blocked" and session and not finish and actor in {desk.s.owner_user_id,desk.artem}
            and tables==p.get("tables") and session["patch"]["actor"]==actor) or (
            finish and not session and state in {"owner","verified","blocked","rejected","approved_read_only"}
            and state==finish.get("prior_state") and actor==desk.s.owner_user_id
            and tables==p.get("tables") and p.get("revision")==finish.get("revision")
            and p.get("artifact")==finish.get("artifact") and p.get("file_hash")==finish.get("file_hash")
            and p.get("raw_events_hash")==finish.get("raw_hash"))
        if not allowed or actor not in desk.reviewers or tables not in (2,3): raise ValueError("Invalid calculation request")
    elif kind=="publish":
        if state!="approved_pending" or actor!=desk.s.owner_user_id: raise ValueError("Invalid publication request")
    elif kind=="recheck":
        if state in ("approved_pending","published","calculating","rechecking","superseded") or actor!=desk.s.owner_user_id: raise ValueError("Invalid recheck request")
    else: raise ValueError("Unknown operation")
    now=time.time()
    wid=desk.db.execute("""INSERT INTO jc_rating_work(job_id,revision,kind,actor,tables_count,snapshot,status,created,updated)
      VALUES(?,?,?,?,?,?,'pending',?,?)""",(i,p["revision"],kind,actor,tables,json.dumps(p,ensure_ascii=False),now,now)).lastrowid
    if kind=="prepare": desk.save(i,"calculating",p,actor)
    elif kind=="recheck": desk.save(i,"rechecking",p,actor)
    target=desk.staff if kind=="prepare" and not p.get("finish_recalc") else desk.s.owner_user_id
    desk.queue(f"work-accepted:{wid}",target,f"{p['title']} #{p['tid']}: "+({"prepare":"расчёт","publish":"импорт и сверка","recheck":"проверка правил"}[kind])+" поставлен в очередь. Можно продолжать общение с Джеком.")
    return True

def heartbeat(db,state):
    db.execute("INSERT OR REPLACE INTO jc_rating_worker_health VALUES(1,?,?)",(time.time(),state))

def claim(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        row=db.execute("SELECT * FROM jc_rating_work WHERE status='pending' ORDER BY CASE kind WHEN 'publish' THEN 0 ELSE 1 END,id LIMIT 1").fetchone()
        if row: db.execute("UPDATE jc_rating_work SET status='running',updated=? WHERE id=?",(time.time(),row["id"]))
        heartbeat(db,"busy" if row else "idle")
        db.commit()
        return row
    except BaseException:
        db.rollback()
        raise

def fail(desk,row,error,*,detail=None,choice=None):
    """Never auto-retry an interrupted write. Reissue table card for failed read-only calculation."""
    with desk.db:
        _,state,p=desk.get(row["job_id"])
        same=p["revision"]==row["revision"]
        kind=row["kind"]
        if (kind=="publish" and same and state=="approved_pending" and p.get("point_pending")
                and not p.get("write_wire") and not p.get("write_receipt")):
            # The live publisher commits its exact wire before sending. With no
            # checkpoint a stale draft can safely be declined after verification.
            desk.reviews().invalidate(p["tid"],row["actor"])
            desk.save(row["job_id"],"blocked",p,row["actor"])
            desk.audit(row["job_id"],row["actor"],"points_preflight_failed")
            state="blocked"
        status="uncertain" if kind=="publish" and state=="approved_pending" else "failed"
        desk.db.execute("UPDATE jc_rating_work SET status=?,error=?,updated=? WHERE id=?",(status,error,time.time(),row["id"]))
        if kind=="prepare" and same and state=="calculating":
            finish=p.pop("finish_recalc",None)
            if finish:
                desk.save(row["job_id"],finish["prior_state"],p,row["actor"])
                desk.audit(row["job_id"],row["actor"],"finish_order_recalculation_failed")
                from .order_confirmation import offer
                offered=offer(desk,row["job_id"],p,choice) if choice else None
                if not offered:
                    desk.queue(f"finish-order-failed:{row['id']}",desk.s.owner_user_id,
                        "Порядок не изменён. "+(detail or "Проверь актуальность Excel и исходных данных; при расхождении опубликованных данных нужна отдельная сверка."))
            elif p.pop("session_recalc",None):
                desk.save(row["job_id"],"blocked",p,row["actor"])
                desk.audit(row["job_id"],row["actor"],"session_clarification_recalculation_failed")
            else:
                p["revision"]+=1
                desk.save(row["job_id"],"tables",p,row["actor"])
                desk.ask_tables(row["job_id"],p)
        if kind=="recheck" and same and state=="rechecking":
            desk.save(row["job_id"],"recheck_failed",p,row["actor"])
        desk.queue(f"work-failure:{row['id']}",desk.s.owner_user_id,
          f"Операция #{row['job_id']} ({kind}) прервана: {error}. "+
          ("Импорт мог состояться; сначала проверь состояние. Повторное утверждение использует тот же ключ." if status=="uncertain" else "Проверь /jc_jobs. Для расчёта выдана новая карточка, если версия ещё актуальна."))
        heartbeat(desk.db,"idle")

def recover(desk):
    """Only under exclusive worker process lock, after previous process has exited."""
    for row in desk.db.execute("SELECT * FROM jc_rating_work WHERE status='running' ORDER BY id").fetchall():
        fail(desk,row,"InterruptedWorker")

def run_one(desk,publisher):
    row=claim(desk.db)
    if row is None: return False
    try:
        i,actor=row["job_id"],row["actor"]
        kind,state,p=desk.get(i)
        if kind!="rating" or p["revision"]!=row["revision"] or p!=json.loads(row["snapshot"]):
            raise ValueError("stale job")
        if row["kind"]=="prepare":
            if state!="calculating" or actor not in desk.reviewers: raise ValueError("stale calculation")
            result_p,result=desk.compute_rating(i,p,actor,row["tables_count"])
            with desk.db:
                _,fresh_state,fresh=desk.get(i)
                if fresh_state!="calculating" or fresh!=json.loads(row["snapshot"]): raise ValueError("changed calculation")
                desk.finish_rating(i,result_p,actor,result)
                desk.db.execute("UPDATE jc_rating_work SET status='done',updated=? WHERE id=?",(time.time(),row["id"]))
                heartbeat(desk.db,"idle")
        elif row["kind"]=="recheck":
            if state!="rechecking" or actor!=desk.s.owner_user_id: raise ValueError("stale recheck")
            updated=desk.load_recheck(p)
            with desk.db:
                _,fresh_state,fresh=desk.get(i)
                if fresh_state!="rechecking" or fresh!=json.loads(row["snapshot"]): raise ValueError("changed recheck")
                desk.finish_recheck(i,updated,actor)
                desk.db.execute("UPDATE jc_rating_work SET status='done',updated=? WHERE id=?",(time.time(),row["id"]))
                heartbeat(desk.db,"idle")
        else:
            if state!="approved_pending" or actor!=desk.s.owner_user_id: raise ValueError("stale publication")
            # Publisher commits each local checkpoint before external I/O.
            publisher.publish_rating(i,p,actor)
            with desk.db:
                _,after,_=desk.get(i)
                if after=="approved_pending": raise ValueError("publication incomplete")
                desk.db.execute("UPDATE jc_rating_work SET status='done',updated=? WHERE id=?",(time.time(),row["id"]))
                heartbeat(desk.db,"idle")
    except Exception as exc:
        log.warning("Rating worker operation failed: id=%s type=%s",row["id"],type(exc).__name__)
        from .finish_order import FinishOrderError
        fail(desk,row,type(exc).__name__,detail=str(exc) if isinstance(exc,FinishOrderError) else None,
             choice=exc.choice if isinstance(exc,FinishOrderError) else None)
    return True

def main():
    import fcntl
    from ..core import Settings,Store
    from ..foundation_health import notify_systemd
    from .desk import ClubDesk
    class CheckpointDesk(ClubDesk):
        def save(self,*args,**kwargs):
            with self.db: return super().save(*args,**kwargs)
        def queue(self,*args,**kwargs):
            with self.db: return super().queue(*args,**kwargs)
    logging.basicConfig(level=logging.INFO)
    s=Settings.from_env()
    if not enabled() or not s.sending_enabled: raise RuntimeError("Rating worker disabled")
    path=Path(s.database_path)
    path.parent.mkdir(parents=True,exist_ok=True)
    fd=os.open(str(path)+".rating-worker.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        store=Store(path)
        desk=ClubDesk(s,store,None)
        publisher=CheckpointDesk(s,store,None)
        if not desk.cfg: raise RuntimeError("Rating worker missing JACK CLUB configuration")
        recover(desk)
        notify_systemd("READY=1")
        while True:
            notify_systemd("WATCHDOG=1")
            if not run_one(desk,publisher): time.sleep(2)
    finally:
        os.close(fd)

if __name__=="__main__": main()
