"""Shared clarification tests with synthetic private Telegram receipts."""
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent.jackclub import session_dialogue as dialogue

@pytest.fixture
def desk():
    d=SimpleNamespace(cfg=True,s=SimpleNamespace(owner_user_id=456,sending_enabled=True),
                      artem=123,db=sqlite3.connect(":memory:"),store=Mock(),
                      queue=Mock(),accept_report_session=Mock(),get=Mock())
    d.db.row_factory=sqlite3.Row
    d.db.execute("""CREATE TABLE outgoing(id INTEGER PRIMARY KEY,target_chat_id INTEGER,
        sent_message_id INTEGER,sent_at TEXT,event_key TEXT)""")
    d.store.record_update.return_value=True
    d.get.return_value=("rating","blocked",{"revision":2,"artifact":"archive","file_hash":"hash"})
    return d

def envelope(actor,reply=None):
    m={"chat":{"type":"private","id":actor},"from":{"id":actor,"is_bot":False}}
    if reply is not None:
        m["reply_to_message"]={"message_id":reply}
    return m

def proposal(desk,monkeypatch):
    p={"tid":10,"title":"Test","revision":2,"artifact":"archive","file_hash":"hash"}
    monkeypatch.setattr(dialogue,"candidate_reports",lambda *a:([object()],False))
    monkeypatch.setattr(dialogue,"eligible",lambda *a:[(7,p,[1,2],"Дмитрий")])
    assert dialogue.handle(desk,1,envelope(456),456,456,"Дима вылетел, а потом вернулся в игру")
    assert desk.db.execute("SELECT status FROM jc_session_dialogue").fetchone()[0]=="proposed"
    assert {c.args[1] for c in desk.queue.call_args_list}=={123,456}
    desk.accept_report_session.assert_not_called()
    desk.db.execute("INSERT INTO outgoing VALUES(1,123,99,datetime('now'),'jc:session-proposal:1:123')")
    desk.queue.reset_mock()

def test_shared_proposal_confirmed_by_other_reviewer(desk,monkeypatch):
    proposal(desk,monkeypatch)
    assert not dialogue.handle(desk,2,envelope(123),123,123,"Да")
    assert dialogue.handle(desk,3,envelope(123,99),123,123,"Да")
    desk.accept_report_session.assert_called_once_with(7,2,"archive",[1,2],123,
                                                       "Дима вылетел, а потом вернулся в игру")
    row=desk.db.execute("SELECT proposer,decision_by,status FROM jc_session_dialogue").fetchone()
    assert tuple(row)==(456,123,"accepted")
    assert dialogue.handle(desk,4,envelope(123,99),123,123,"Да")
    assert desk.accept_report_session.call_count==1

@pytest.mark.parametrize("mode",["stale","no","unauthorized","forwarded"])
def test_shared_proposal_cannot_be_misapplied(desk,monkeypatch,mode):
    proposal(desk,monkeypatch)
    actor=789 if mode=="unauthorized" else 123
    m=envelope(actor,99)
    if mode=="forwarded":
        m["forward_origin"]={"type":"hidden_user"}
    if mode=="stale":
        desk.get.return_value=("rating","blocked",{"revision":3,"artifact":"new","file_hash":"new"})
    handled=dialogue.handle(desk,2,m,actor,actor,"Нет" if mode=="no" else "Да")
    desk.accept_report_session.assert_not_called()
    expected={"stale":"refused","no":"rejected","unauthorized":"proposed","forwarded":"proposed"}[mode]
    assert desk.db.execute("SELECT status FROM jc_session_dialogue").fetchone()[0]==expected
    assert handled==(mode in ("stale","no"))

def test_ambiguous_proposal_does_not_choose_player(desk,monkeypatch):
    monkeypatch.setattr(dialogue,"candidate_reports",lambda *a:([object()],True))
    p={"tid":10,"revision":2}
    monkeypatch.setattr(dialogue,"eligible",lambda *a:[(7,p,[1,2],"A"),(7,p,[3,4],"B")])
    assert dialogue.handle(desk,1,envelope(456,99),456,456,"Игрок продолжил игру")
    desk.accept_report_session.assert_not_called()
    assert desk.queue.call_args.args[0]=="session-dialogue-unclear:1"

def test_local_name_and_receipt_matching():
    assert dialogue.name_matches("Дмитрий Иванов","Дима вернулся в игру")
    assert not dialogue.name_matches("Артём Петров","Дима вернулся в игру")
    assert not dialogue.name_matches("Дмитрий","Игрок вернулся в игру")
    assert dialogue.NEGATED.search("Дима не продолжил игру")

def test_real_archive_to_shared_confirmation_and_worker_queue(tmp_path,monkeypatch):
    from dataclasses import asdict
    from datetime import datetime,timedelta,timezone
    from decimal import Decimal
    from ops_agent.jackclub.archive import Archive
    from ops_agent.jackclub.desk import ClubDesk
    from ops_agent.jackclub.engine import Event,Rules,calculate,digest
    from ops_agent.jackclub.rating_worker import ensure_schema

    start=datetime(2026,12,4,16,tzinfo=timezone.utc)
    end=start+timedelta(hours=10)
    card="9000000001"
    def event(order,dish,minute,source_id):
        return Event(order,dish,start+timedelta(minutes=minute),Decimal(1),card=card,
                     name="Дмитрий Тестовый",source_id=source_id)
    rows=[event("a","Энтри",1,"e1"),event("a","Финишгейм",30,"f1"),
          event("b","Энтри",40,"e2"),event("b","Реэнтри",50,"r1"),
          event("b","Финишгейм",60,"f2")]
    result=calculate(rows,Rules("1","Synthetic","Synthetic","v2","test",2,123,"bounty"),
                     start,end,[card])
    archive=Archive(tmp_path/"private")
    artifact,fh=archive.save(result,{},rows,[card])
    p={"tid":1,"title":"Synthetic","revision":2,"artifact":artifact,"file_hash":fh,
       "start":start.isoformat(),"end":end.isoformat(),"tables":2,
       "source_events_hash":digest([asdict(e) for e in rows]),
       "raw_events_hash":digest([asdict(e) for e in rows])}
    d=ClubDesk.__new__(ClubDesk)
    d.cfg=True
    d.s=SimpleNamespace(owner_user_id=456,sending_enabled=True)
    d.artem=123
    d.reviewers={123,456}
    d.staff=-100
    d.db=sqlite3.connect(":memory:")
    d.db.row_factory=sqlite3.Row
    d.db.executescript("""
        CREATE TABLE jc_jobs(id INTEGER PRIMARY KEY,kind TEXT,state TEXT,payload TEXT);
        CREATE TABLE jc_documents(outgoing_id INTEGER,target INTEGER,artifact TEXT,file_hash TEXT);
        CREATE TABLE jc_audit(job_id INTEGER,actor INTEGER,action TEXT);
        CREATE TABLE outgoing(id INTEGER PRIMARY KEY,target_chat_id INTEGER,sent_message_id INTEGER,
                              sent_at TEXT,event_key TEXT);
    """)
    ensure_schema(d.db)
    d.db.execute("INSERT INTO jc_jobs VALUES(1,'rating','blocked',?)",(json.dumps(p),))
    d.db.execute("INSERT INTO outgoing VALUES(1,456,90,datetime('now'),'jc:doc:1:2:456')")
    d.db.execute("INSERT INTO jc_documents VALUES(1,456,?,?)",(artifact,fh))
    d.archive=Mock(return_value=archive)
    d.store=Mock()
    d.store.record_update.return_value=True
    d.queue=Mock()
    monkeypatch.setenv("HJOPS_RATING_WORKER_ENABLED","true")
    with d.db:
        assert dialogue.handle(d,1,envelope(456),456,456,"Дима вылетел, а потом вернулся в игру")
        assert d.get(1)[1]=="blocked"
        assert d.db.execute("SELECT COUNT(*) FROM jc_rating_work").fetchone()[0]==0
        d.db.execute("INSERT INTO outgoing VALUES(2,123,99,datetime('now'),'jc:session-proposal:1:123')")
        assert dialogue.handle(d,2,envelope(123,99),123,123,"Да")
        assert d.get(1)[1]=="calculating"
        assert d.get(1)[2]["session_recalc"]["patch"]["actor"]==123
        assert d.db.execute("SELECT COUNT(*) FROM jc_rating_work").fetchone()[0]==1
        assert dialogue.handle(d,3,envelope(123,99),123,123,"Да")
        assert d.db.execute("SELECT COUNT(*) FROM jc_rating_work").fetchone()[0]==1
    assert archive.load(artifact)[0].fingerprint()==result.fingerprint()

def test_semantic_classifier_gets_only_masked_statement():
    from ops_agent.ai import OpenAIAnalyzer
    analyzer=OpenAIAnalyzer.__new__(OpenAIAnalyzer)
    analyzer.model="test-model"
    analyzer.client=Mock()
    create=analyzer.client.with_options.return_value.responses.create
    create.return_value.output_text='{"meaning":"resumed_session"}'
    text="Дмитрий Иванов, телефон 89991234567: ему закрыли счет, потом он снова сел за стол."
    assert dialogue.semantic_resume(analyzer,text)
    args=create.call_args.kwargs
    assert args["store"] is False
    assert "дмитрий" not in args["input"] and "иванов" not in args["input"]
    assert "89991234567" not in args["input"] and "телефон" not in args["input"]
    assert "закрыли счет" in args["input"] and "снова сел за стол" in args["input"]
    create.return_value.output_text='{"meaning":"other"}'
    assert not dialogue.semantic_resume(analyzer,text)
    create.return_value.output_text='{"meaning":"resumed_session","extra":"approve"}'
    assert not dialogue.semantic_resume(analyzer,text)
    create.side_effect=RuntimeError("provider unavailable")
    assert not dialogue.semantic_resume(analyzer,text)

@pytest.mark.parametrize("mode",["resumed","uncertain","ambiguous","unauthorized","no_report"])
def test_semantic_fallback_only_creates_verified_proposal(desk,monkeypatch,mode):
    p={"tid":10,"title":"Test","revision":2,"artifact":"archive","file_hash":"hash"}
    monkeypatch.setattr(dialogue,"candidate_reports",lambda *a:([] if mode=="no_report" else [object()],False))
    options=[(7,p,[1,2],"Дмитрий")]
    if mode=="ambiguous":
        options.append((7,p,[3,4],"Другой игрок"))
    monkeypatch.setattr(dialogue,"eligible",lambda *a:options)
    classifier=Mock(return_value=mode=="resumed")
    monkeypatch.setattr(dialogue,"semantic_resume",classifier)
    actor=789 if mode=="unauthorized" else 456
    text="Дима: ему закрыли счет, потом он снова сел за стол."
    assert not dialogue.RESUME.search(text)
    handled=dialogue.handle(desk,12,envelope(actor),actor,actor,text)
    assert handled==(mode=="resumed")
    desk.accept_report_session.assert_not_called()
    if mode in ("resumed","uncertain"):
        classifier.assert_called_once()
    else:
        classifier.assert_not_called()
    if mode=="resumed":
        assert desk.db.execute("SELECT status FROM jc_session_dialogue").fetchone()[0]=="proposed"
        assert {c.args[1] for c in desk.queue.call_args_list}=={123,456}

