"""Durable, isolated approval journal. Caller authenticates Telegram update/chat.
Never writes to Mini App or iiko. Store in a private local state directory.
"""
from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone
import os, sqlite3
from .engine import Approval, authorized_payload

class ReviewStore:
    def __init__(self,path,artem_id,owner_id):
        if type(artem_id) is not int or type(owner_id) is not int or min(artem_id,owner_id)<=0 or artem_id==owner_id: raise ValueError('distinct authorized reviewers required')
        self.path=Path(path);self.artem_id=artem_id;self.owner_id=owner_id
        self.path.parent.mkdir(parents=True,exist_ok=True)
        fd=os.open(self.path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600);os.close(fd)
        if self.path.stat().st_mode & 0o077: raise ValueError('unsafe journal permissions')
        with closing(self.connect()) as db,db:
            db.executescript('''CREATE TABLE IF NOT EXISTS reviews(tournament TEXT PRIMARY KEY, digest TEXT NOT NULL, file_hash TEXT NOT NULL, state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, tournament TEXT NOT NULL, digest TEXT NOT NULL, actor INTEGER NOT NULL, action TEXT NOT NULL, at TEXT NOT NULL);''')
    def connect(self): return sqlite3.connect(self.path,timeout=10,isolation_level=None)
    def log(self,db,tournament,h,actor,action): db.execute('INSERT INTO audit(tournament,digest,actor,action,at) VALUES(?,?,?,?,?)',(tournament,h,actor,action,datetime.now(timezone.utc).isoformat()))
    def submit(self,result,file_hash):
        if not result.ready: raise ValueError('blocking issues')
        if result.rules.tables_confirmed_by!=self.artem_id: raise ValueError('table answer not from Artem')
        if len(file_hash)!=64 or any(c not in '0123456789abcdef' for c in file_hash): raise ValueError('invalid file hash')
        t=result.rules.tournament_id;h=result.fingerprint()
        with closing(self.connect()) as db,db:
            db.execute('BEGIN IMMEDIATE');old=db.execute('SELECT digest,file_hash,state FROM reviews WHERE tournament=?',(t,)).fetchone()
            if old and old[:2]==(h,file_hash) and old[2]!='rejected': return old[2]
            db.execute('INSERT INTO reviews VALUES(?,?,?,?) ON CONFLICT(tournament) DO UPDATE SET digest=excluded.digest,file_hash=excluded.file_hash,state=excluded.state',(t,h,file_hash,'awaiting_artem'));self.log(db,t,h,0,'submit');return 'awaiting_artem'
    def decide(self,t,h,file_hash,actor,accept):
        with closing(self.connect()) as db,db:
            db.execute('BEGIN IMMEDIATE');row=db.execute('SELECT digest,file_hash,state FROM reviews WHERE tournament=?',(t,)).fetchone()
            if not row or row[:2]!=(h,file_hash): raise ValueError('stale approval')
            state=row[2]
            # Crash-safe retry across the separate workflow journal and bot database.
            if accept and ((actor==self.artem_id and state in ('awaiting_owner','approved')) or (actor==self.owner_id and state=='approved')):
                return state
            if not accept and state=='rejected' and actor in (self.artem_id,self.owner_id):
                return state
            if state=='awaiting_artem' and actor==self.artem_id: new='awaiting_owner' if accept else 'rejected'
            elif state=='awaiting_owner' and actor==self.owner_id: new='approved' if accept else 'rejected'
            else: raise ValueError('wrong reviewer or state')
            db.execute('UPDATE reviews SET state=? WHERE tournament=?',(new,t));self.log(db,t,h,actor,new);return new
    def payload(self,result,file_hash):
        t=result.rules.tournament_id;h=result.fingerprint()
        with closing(self.connect()) as db:
            row=db.execute('SELECT digest,file_hash,state FROM reviews WHERE tournament=?',(t,)).fetchone()
            if row!=(h,file_hash,'approved'): raise ValueError('exact reviewed file and calculation required')
        # A future sender must acquire server-side idempotency and validate state again.
        return authorized_payload(result,[Approval(h,self.artem_id,'artem'),Approval(h,self.owner_id,'owner')],self.artem_id,self.owner_id)
