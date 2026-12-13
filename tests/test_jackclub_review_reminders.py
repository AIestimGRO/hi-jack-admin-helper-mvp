"""R4.8.1: reminders survive restarts, stop on approval and stay in the correct DM."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from ops_agent.jackclub.desk import ClubDesk, outgoing_allowed

def fixture():
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    db.executescript("""
    CREATE TABLE jc_jobs(id INTEGER PRIMARY KEY,kind TEXT,state TEXT,payload TEXT);
    CREATE TABLE outgoing(id INTEGER PRIMARY KEY,event_key TEXT UNIQUE,target_chat_id INTEGER,text TEXT,sent_at TEXT,sent_message_id INTEGER);
    CREATE TABLE jc_documents(outgoing_id INTEGER PRIMARY KEY,target INTEGER,artifact TEXT,file_hash TEXT);
    """)
    p={"revision":1,"title":"Test","tid":125,"artifact":"a","file_hash":"b"}
    db.execute("INSERT INTO jc_jobs VALUES(1,'rating','artem',?)",(json.dumps(p),))
    start=datetime(2026,12,3,10,tzinfo=timezone.utc)
    db.execute("INSERT INTO outgoing VALUES(1,'jc:doc:1:1:123',123,'Excel',?,42)",(start.isoformat(),))
    desk=ClubDesk.__new__(ClubDesk)
    desk.db=db
    desk.artem=123
    def queue(key,target,text):
        db.execute("INSERT OR IGNORE INTO outgoing(event_key,target_chat_id,text) VALUES(?,?,?)",("jc:"+key,target,text))
    desk.queue=queue
    settings=SimpleNamespace(sending_enabled=True,owner_user_id=456)
    store=SimpleNamespace(conn=db)
    return db,desk,start,settings,store

def test_review_reminders_are_persistent_and_stop():
    db,desk,start,s,store=fixture()
    desk.remind_reviewers(start+timedelta(minutes=19))
    assert db.execute("SELECT COUNT(*) FROM outgoing").fetchone()[0]==1
    desk.remind_reviewers(start+timedelta(minutes=20))
    desk.remind_reviewers(start+timedelta(minutes=21))
    assert db.execute("SELECT COUNT(*) FROM outgoing").fetchone()[0]==2
    desk.remind_reviewers(start+timedelta(minutes=60))
    rows=db.execute("SELECT * FROM outgoing WHERE event_key LIKE 'jc:review-reminder:%' ORDER BY id").fetchall()
    assert [r["event_key"] for r in rows]==["jc:review-reminder:1:1:1","jc:review-reminder:1:1:3"]
    with patch("ops_agent.jackclub.desk.config",return_value=(-200,-100,123,{456})):
        assert not outgoing_allowed(s,store,rows[0])
        assert outgoing_allowed(s,store,rows[1])
        db.execute("UPDATE jc_jobs SET state='owner'")
        assert not outgoing_allowed(s,store,rows[1])
        desk.remind_reviewers(start+timedelta(minutes=80))
        assert db.execute("SELECT COUNT(*) FROM outgoing").fetchone()[0]==3

def test_no_receipt_means_no_timer_and_revision_invalidates():
    db,desk,start,s,store=fixture()
    db.execute("UPDATE outgoing SET sent_message_id=NULL")
    desk.remind_reviewers(start+timedelta(hours=1))
    assert db.execute("SELECT COUNT(*) FROM outgoing").fetchone()[0]==1
    db.execute("UPDATE outgoing SET sent_message_id=42")
    desk.remind_reviewers(start+timedelta(minutes=20))
    row=db.execute("SELECT * FROM outgoing WHERE id=2").fetchone()
    db.execute("UPDATE jc_jobs SET payload=?",(json.dumps({"revision":2}),))
    with patch("ops_agent.jackclub.desk.config",return_value=(-200,-100,123,{456})):
        assert not outgoing_allowed(s,store,row)

def test_owner_observer_copy_authorization():
    db,desk,start,s,store=fixture()
    db.execute("INSERT INTO outgoing VALUES(2,'jc:doc:1:1:456:watch',456,'Copy',NULL,NULL)")
    db.execute("INSERT INTO jc_documents VALUES(2,456,'a','b')")
    row=db.execute("SELECT * FROM outgoing WHERE id=2").fetchone()
    with patch("ops_agent.jackclub.desk.config",return_value=(-200,-100,123,{456})):
        assert outgoing_allowed(s,store,row)
        db.execute("UPDATE jc_jobs SET state='owner'")
        assert not outgoing_allowed(s,store,row)


def test_resend_exact_artifact_does_not_change_revision():
    from unittest.mock import Mock
    db,desk,start,s,store=fixture()
    desk.s=s
    desk.archive=Mock()
    desk.archive.return_value.file_hash.return_value="b"
    desk.doc=Mock()
    desk.audit=Mock()
    desk.reviews=Mock()
    desk.archive.return_value.load.return_value=(SimpleNamespace(ready=True,publication_ready=True,importable_players=(),omitted_players=(),players=()),{})
    desk.resend_excel(125,456,500)
    args,kwargs=desk.doc.call_args
    assert args[0]==1 and args[2]==456 and args[4][0][1]=="jc:owner:1" and args[5]==1
    state,payload=db.execute("SELECT state,payload FROM jc_jobs").fetchone()
    assert state=="owner" and json.loads(payload)["revision"]==1
    assert json.loads(payload)["approval_policy"]=="owner_only"
    desk.reviews.return_value.submit_owner.assert_called_once()
    desk.doc.reset_mock()
    desk.resend_excel(125,456,501)
    assert desk.doc.call_args.args[4][0][1]=="jc:owner:1"

def test_resend_authorized_only_for_current_revision():
    db,desk,start,s,store=fixture()
    db.execute("INSERT INTO outgoing VALUES(2,'jc:doc:1:1:123:r500',123,'Copy',NULL,NULL)")
    db.execute("INSERT INTO jc_documents VALUES(2,123,'a','b')")
    row=db.execute("SELECT * FROM outgoing WHERE id=2").fetchone()
    with patch("ops_agent.jackclub.desk.config",return_value=(-200,-100,123,{456})):
        assert outgoing_allowed(s,store,row)
        db.execute("UPDATE jc_jobs SET state='owner'")
        assert not outgoing_allowed(s,store,row)
