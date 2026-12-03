"""Durable, isolated approval journal. Caller authenticates Telegram update/chat.
Never writes to Mini App or iiko. Store in a private local state directory.
"""
from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone
import os, sqlite3
from .engine import Approval, authorized_payload

class ReviewStore:
    def __init__(self,path,artem_id,owner_id,supervisors=()):
        if type(artem_id) is not int or type(owner_id) is not int or min(artem_id,owner_id)<=0 or artem_id==owner_id: raise ValueError('distinct authorized reviewers required')
        self.path=Path(path);self.artem_id=artem_id;self.owner_id=owner_id
        self.preliminary_reviewers={artem_id,owner_id,*supervisors}
        if any(type(x) is not int or x<=0 for x in self.preliminary_reviewers): raise ValueError('invalid reviewer')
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
        if result.rules.tables_confirmed_by not in self.preliminary_reviewers: raise ValueError('unauthorized table confirmation')
        if len(file_hash)!=64 or any(c not in '0123456789abcdef' for c in file_hash): raise ValueError('invalid file hash')
        t=result.rules.tournament_id;h=result.fingerprint()
        with closing(self.connect()) as db,db:
            db.execute('BEGIN IMMEDIATE');old=db.execute('SELECT digest,file_hash,state FROM reviews WHERE tournament=?',(t,)).fetchone()
            if old and old[:2]==(h,file_hash) and old[2]!='rejected': return old[2]
            db.execute('INSERT INTO reviews VALUES(?,?,?,?) ON CONFLICT(tournament) DO UPDATE SET digest=excluded.digest,file_hash=excluded.file_hash,state=excluded.state',(t,h,file_hash,'awaiting_artem'));self.log(db,t,h,0,'submit');return 'awaiting_artem'
    def invalidate(self,t,actor):
        with closing(self.connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT digest FROM reviews WHERE tournament=?",(str(t),)).fetchone()
            if row:
                db.execute("UPDATE reviews SET state='rejected' WHERE tournament=?",(str(t),))
                self.log(db,str(t),row[0],actor,"invalidated")
    def decide(self,t,h,file_hash,actor,accept,*,preliminary=False):
        with closing(self.connect()) as db,db:
            db.execute('BEGIN IMMEDIATE');row=db.execute('SELECT digest,file_hash,state FROM reviews WHERE tournament=?',(t,)).fetchone()
            if not row or row[:2]!=(h,file_hash): raise ValueError('stale approval')
            state=row[2]
            # Crash-safe retry across the separate workflow journal and bot database.
            is_preliminary=actor==self.artem_id or (preliminary and actor in self.preliminary_reviewers)
            if accept and ((is_preliminary and state in ('awaiting_owner','approved')) or (actor==self.owner_id and not preliminary and state=='approved')):
                return state
            if not accept and state=='rejected' and (is_preliminary or actor==self.owner_id):
                return state
            if state=='awaiting_artem' and is_preliminary: new='awaiting_owner' if accept else 'rejected'
            elif state=='awaiting_owner' and actor==self.owner_id and not preliminary: new='approved' if accept else 'rejected'
            else: raise ValueError('wrong reviewer or state')
            db.execute('UPDATE reviews SET state=? WHERE tournament=?',(new,t));self.log(db,t,h,actor,new);return new
    def approved_by(self,result,file_hash):
        t=result.rules.tournament_id;h=result.fingerprint()
        with closing(self.connect()) as db:
            row=db.execute('SELECT digest,file_hash,state FROM reviews WHERE tournament=?',(t,)).fetchone()
            if row!=(h,file_hash,'approved'): raise ValueError('exact reviewed file and calculation required')
            actor=db.execute("SELECT actor FROM audit WHERE tournament=? AND digest=? AND action='awaiting_owner' ORDER BY id DESC LIMIT 1",(t,h)).fetchone()
            if not actor or actor[0] not in self.preliminary_reviewers: raise ValueError('missing preliminary reviewer')
            return actor[0]
    def payload(self,result,file_hash):
        if self.approved_by(result,file_hash)!=self.artem_id: raise ValueError('staging requires distinct reviewers')
        h=result.fingerprint()
        return authorized_payload(result,[Approval(h,self.artem_id,'artem'),Approval(h,self.owner_id,'owner')],self.artem_id,self.owner_id)
