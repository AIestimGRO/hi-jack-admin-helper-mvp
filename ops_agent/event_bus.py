"""Durable transactional event journal and consumer delivery. No message bodies or secrets."""
import json
import re
import time
import uuid

def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS foundation_events(
        id INTEGER PRIMARY KEY AUTOINCREMENT, event_key TEXT UNIQUE NOT NULL,
        topic TEXT NOT NULL, entity INTEGER NOT NULL, payload TEXT NOT NULL,
        created REAL NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS foundation_subscriptions(
        consumer TEXT NOT NULL, topic TEXT NOT NULL, PRIMARY KEY(consumer,topic))""")
    db.execute("""CREATE TABLE IF NOT EXISTS foundation_deliveries(
        consumer TEXT NOT NULL, event_id INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
        attempts INTEGER NOT NULL DEFAULT 0, due REAL NOT NULL DEFAULT 0, lease TEXT,
        PRIMARY KEY(consumer,event_id))""")
    db.execute("CREATE INDEX IF NOT EXISTS foundation_delivery_due ON foundation_deliveries(consumer,state,due,event_id)")

def publish(db,key,topic,entity,payload=None):
    if not re.fullmatch(r"[a-z][a-z0-9_.-]{1,63}",topic) or type(entity) is not int:
        raise ValueError("Invalid event")
    if not isinstance(key,str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}",key): raise ValueError("Invalid event key")
    data=payload or {}
    # Only bounded metadata; never accept arbitrary user text or source documents.
    if not isinstance(data,dict) or len(data)>12 or any(
        not re.fullmatch(r"[a-z_]{1,32}",k) or (type(v) not in (int,bool,type(None)) and
        not (isinstance(v,str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}",v))) for k,v in data.items()):
        raise ValueError("Invalid event metadata")
    raw=json.dumps(data,sort_keys=True,separators=(",",":"))
    db.execute("INSERT OR IGNORE INTO foundation_events(event_key,topic,entity,payload,created) VALUES(?,?,?,?,?)",(key,topic,entity,raw,time.time()))
    row=db.execute("SELECT id,topic,entity,payload FROM foundation_events WHERE event_key=?",(key,)).fetchone()
    if tuple(row[1:])!=(topic,entity,raw): raise ValueError("Event key conflict")
    db.execute("INSERT OR IGNORE INTO foundation_deliveries(consumer,event_id) SELECT consumer,? FROM foundation_subscriptions WHERE topic=?",(row[0],topic))
    return row[0]

def subscribe(db,consumer,topic,*,replay=False):
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,48}",consumer): raise ValueError("Invalid consumer")
    db.execute("INSERT OR IGNORE INTO foundation_subscriptions VALUES(?,?)",(consumer,topic))
    if replay:
        db.execute("INSERT OR IGNORE INTO foundation_deliveries(consumer,event_id) SELECT ?,id FROM foundation_events WHERE topic=?",(consumer,topic))

def claim(db,consumer,*,now=None,lease_seconds=60):
    now=time.time() if now is None else now
    db.execute("BEGIN IMMEDIATE")
    try:
        # Expired fifth attempt becomes dead, including crashes without fail().
        db.execute("UPDATE foundation_deliveries SET state='dead',lease=NULL WHERE consumer=? AND state='running' AND due<=? AND attempts>=5",(consumer,now))
        row=db.execute("""SELECT e.id,e.topic,e.entity,e.payload,d.attempts,e.created FROM foundation_deliveries d
          JOIN foundation_events e ON e.id=d.event_id WHERE d.consumer=? AND d.state IN ('pending','running')
          AND d.due<=? AND d.attempts<5 ORDER BY CASE e.topic WHEN 'rating.state' THEN 0 WHEN 'delivery.failure' THEN 0 ELSE 1 END,e.id LIMIT 1""",(consumer,now)).fetchone()
        if row is None: db.commit();return None
        lease=uuid.uuid4().hex
        db.execute("UPDATE foundation_deliveries SET state='running',attempts=attempts+1,due=?,lease=? WHERE consumer=? AND event_id=?",(now+lease_seconds,lease,consumer,row[0]))
        db.commit()
        return dict(id=row[0],topic=row[1],entity=row[2],payload=json.loads(row[3]),attempt=row[4]+1,lease=lease,created=row[5])
    except BaseException: db.rollback();raise

def ack(db,consumer,event):
    return db.execute("UPDATE foundation_deliveries SET state='done',lease=NULL WHERE consumer=? AND event_id=? AND state='running' AND lease=?",(consumer,event["id"],event["lease"])).rowcount==1

def fail(db,consumer,event,*,now=None):
    now=time.time() if now is None else now
    return db.execute("UPDATE foundation_deliveries SET state=?,due=?,lease=NULL WHERE consumer=? AND event_id=? AND state='running' AND lease=?",
        ("dead" if event["attempt"]>=5 else "pending",now+min(300,2**event["attempt"]*5),consumer,event["id"],event["lease"])).rowcount==1
