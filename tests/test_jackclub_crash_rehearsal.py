"""Actual child termination with durable local jobs and synthetic remote receipt."""
import os
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch, Mock
from ops_agent.core import Store
from ops_agent.jackclub.desk import ClubDesk
from ops_agent.jackclub.rating_worker import enqueue,run_one,recover

def make(path):
    store=Store(path)
    settings=SimpleNamespace(owner_user_id=456)
    with patch("ops_agent.jackclub.desk.config",return_value=(-200,-100,123,{456})):
        desk=ClubDesk(settings,store,None)
    return store,desk

def test_child_exit_before_and_after_synthetic_remote_commit(tmp_path):
    for stage in ("before","after"):
        path=tmp_path/(stage+".sqlite")
        remote=tmp_path/(stage+"-remote.sqlite")
        store,desk=make(path)
        p={"tid":125,"title":"Synthetic","revision":1}
        with store.conn, patch.dict(os.environ,{"HJOPS_RATING_WORKER_ENABLED":"true"}):
            i=desk.create("rating","approved_pending",p,456)
            assert enqueue(desk,i,p,456,"publish")
        store.conn.close()
        code="""
import sys,os,sqlite3
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
from ops_agent.core import Store
from ops_agent.jackclub.desk import ClubDesk
from ops_agent.jackclub.rating_worker import run_one
store=Store(Path(sys.argv[1]))
with patch('ops_agent.jackclub.desk.config',return_value=(-200,-100,123,{456})):
    desk=ClubDesk(SimpleNamespace(owner_user_id=456),store,None)
def publish(i,p,actor):
    p['write_wire']={'idempotency_key':'synthetic'}
    with store.conn: desk.save(i,'approved_pending',p,actor)
    if sys.argv[3]=='after':
        with sqlite3.connect(sys.argv[2]) as db:
            db.execute('CREATE TABLE receipt(key TEXT PRIMARY KEY)')
            db.execute("INSERT INTO receipt VALUES('synthetic')")
    os._exit(73)
run_one(desk,SimpleNamespace(publish_rating=publish))
"""
        r=subprocess.run([sys.executable,"-c",code,str(path),str(remote),stage],timeout=20)
        assert r.returncode==73
        store,desk=make(path)
        recover(desk)
        assert desk.get(i)[1]=="approved_pending"
        assert desk.get(i)[2]["write_wire"]=={"idempotency_key":"synthetic"}
        assert store.conn.execute("SELECT status FROM jc_rating_work").fetchone()[0]=="uncertain"
        publisher=Mock()
        assert not run_one(desk,publisher)
        publisher.publish_rating.assert_not_called()
        assert remote.exists()==(stage=="after")
        if remote.exists():
            with sqlite3.connect(remote) as db:
                assert db.execute("SELECT COUNT(*) FROM receipt").fetchone()[0]==1
        store.conn.close()
