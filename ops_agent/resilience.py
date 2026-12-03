"""Cross-process circuit breaker on a separate local SQLite journal.

Opt-in. No automatic retries of external operations, especially writes.
"""
import os
import logging
import sqlite3
import time
import uuid
from contextlib import contextmanager, closing
from pathlib import Path

class CircuitOpen(RuntimeError): pass

def path():
    p=Path(os.environ.get("HJOPS_FOUNDATION_DB",str(Path(os.environ.get("HJOPS_DATABASE_PATH","data/hj-ops-agent.sqlite")).with_name("foundation.sqlite"))))
    return p

@contextmanager
def connection():
    p=path();p.parent.mkdir(parents=True,exist_ok=True)
    fd=os.open(p,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600);os.close(fd)
    if p.stat().st_mode & 0o077: raise RuntimeError("Foundation database must be private")
    with closing(sqlite3.connect(p,timeout=5)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS circuit_state(
              service TEXT PRIMARY KEY, failures INTEGER NOT NULL, until REAL NOT NULL,
              probe TEXT, epoch INTEGER NOT NULL)""")
        yield db

class Breaker:
    def __init__(self,service,threshold=3,cooldown=120,clock=time.time):
        self.service,self.threshold,self.cooldown,self.clock=service,threshold,cooldown,clock
    def before(self):
        now=self.clock()
        with connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT failures,until,probe,epoch FROM circuit_state WHERE service=?",(self.service,)).fetchone()
            if not row:
                db.execute("INSERT INTO circuit_state VALUES(?,0,0,NULL,0)",(self.service,));db.commit();return (0,None)
            failures,until,probe,epoch=row
            if until>now: db.rollback();raise CircuitOpen(self.service)
            if failures>=self.threshold:
                token=uuid.uuid4().hex
                db.execute("UPDATE circuit_state SET probe=?,until=?,epoch=epoch+1 WHERE service=?",(token,now+self.cooldown,self.service))
                db.commit();return (epoch+1,token)
            db.commit();return (epoch,None)
    def after(self,ticket,outcome):
        epoch,probe=ticket
        with connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT failures,until,probe,epoch FROM circuit_state WHERE service=?",(self.service,)).fetchone()
            if not row or row[3]!=epoch or row[2]!=probe: db.rollback();return
            failures=row[0]
            if outcome=="ok": failures=0
            elif outcome=="failure": failures+=1
            elif probe: # neutral failure during a half-open probe is not evidence of recovery
                failures=max(failures,self.threshold)
            until=self.clock()+self.cooldown if failures>=self.threshold else 0
            bump=int(bool(probe) or until>0)
            db.execute("UPDATE circuit_state SET failures=?,until=?,probe=NULL,epoch=epoch+? WHERE service=?",(failures,until,bump,self.service))
            db.commit()

def transient(exc):
    status=getattr(exc,"status_code",getattr(exc,"status",getattr(exc,"code",None)))
    if type(status) is int: return status in (0,408,429) or 500<=status<=599
    if type(exc).__name__ in ("APITimeoutError","APIConnectionError","RateLimitError","InternalServerError","TimeoutError","ConnectionError"): return True
    # Existing sanitized adapter errors carry no response body.
    import re
    msg=str(exc)
    match=re.fullmatch(r"HTTP (\d{3})",msg)
    if match: return int(match[1]) in (408,429) or int(match[1])>=500
    return type(exc).__name__ in ("ApiError","JacksideError","TelegramError")

def guarded(service,call,*,blocked=None,classify=transient):
    if os.getenv("HJOPS_CIRCUIT_BREAKER_ENABLED")!="true": return call()
    breaker=Breaker(service)
    try: ticket=breaker.before()
    except CircuitOpen:
        if blocked: raise blocked() from None
        raise
    try: result=call()
    except Exception as exc:
        try: breaker.after(ticket,"failure" if classify(exc) else "neutral")
        except Exception: logging.warning("Circuit bookkeeping unavailable: %s",service)
        raise
    else:
        try: breaker.after(ticket,"ok")
        except Exception: logging.warning("Circuit bookkeeping unavailable after success: %s",service)
        return result
