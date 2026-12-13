"""Regression coverage for the explicit session overlay; synthetic rows only."""
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
import copy
import pytest

from ops_agent.jackclub.engine import Event,Rules,calculate
from ops_agent.jackclub.corrections import apply_corrections, propose_resumed_session

CARD="9000000001"
START=datetime(2026,12,4,16,tzinfo=timezone.utc)
END=START+timedelta(hours=10)

def sample():
    def row(order,dish,minute,sid,quantity=1,identity=CARD):
        return Event(order,dish,START+timedelta(minutes=minute),D(quantity),card=identity,source_id=sid)
    return [row("a","Энтри",1,"e1"),row("a","Реэнтри",10,"r1",2),
            row("a","Финишгейм",30,"f1"),row("b","Энтри",40,"e2"),
            row("b","Реэнтри",50,"r2",2),row("b","Финишгейм",60,"f2"),
            row("c","Энтри",2,"unknown",identity="")]

def patch():
    return {"kind":"resumed_session","target":CARD,"actor":123,"reason":"Подтверждено возобновление игры",
            "fields":{"primary_ids":["e1","e2"],"finish_ids":["f1","f2"],"keep_primary":"e1","keep_finish":"f2"}}

def test_session_recalculates_without_changing_source_or_unknown_player():
    source=sample()
    original=copy.deepcopy(source)
    result,issues=apply_corrections(source,[patch()],START,END)
    assert source==original
    assert [e.source_id for e in result]==["e1","r1","r2","f2","unknown"]
    rules=Rules("1","Synthetic","Synthetic","v2","test",2,123,"bounty")
    initial=calculate(source,rules,START,END,[CARD])
    corrected=calculate(result,rules,START,END,[CARD],source_issues=issues)
    assert corrected.players[0].quantities[:4]==(D(1),D(0),D(4),D(0))
    assert corrected.players[0].finish==source[5].time
    assert corrected.bank==initial.bank-100
    assert {i.code for i in corrected.issues if i.blocking}=={"missing_card"}
    assert not corrected.ready and corrected.fingerprint()!=initial.fingerprint()
    assert any(i.code=="manual_correction" and not i.blocking for i in corrected.issues)

@pytest.mark.parametrize("field,value",[
    ("keep_finish","f1"),("primary_ids",["e1"]),("finish_ids",["f1","f2","unknown"]),
    ("keep_primary","r1"),("finish_ids",["f1","f1"])
])
def test_rejects_changed_or_wrong_evidence(field,value):
    p=patch()
    p["fields"][field]=value
    with pytest.raises(ValueError):
        apply_corrections(sample(),[p],START,END)

def test_duplicate_source_id_blocks_overlay():
    rows=sample()
    with pytest.raises(ValueError):
        apply_corrections(rows+[rows[0]],[patch()],START,END)

def test_unknown_identity_not_merged():
    p=patch()
    p["target"]="9000000002"
    with pytest.raises(ValueError):
        apply_corrections(sample(),[p],START,END)


def test_proposal_derives_exact_rows_without_mutating_source():
    rows=sample()
    original=copy.deepcopy(rows)
    proposal=propose_resumed_session(rows,CARD,START,END,123,"Подтверждено возобновление игры")
    assert proposal==patch()
    assert rows==original
    retained,_=apply_corrections(rows,[proposal],START,END)
    assert [e.source_id for e in retained]==["e1","r1","r2","f2","unknown"]


@pytest.mark.parametrize("change",["mixed","entry_tie","finish_tie","unverified"])
def test_proposal_does_not_guess_ambiguous_evidence(change):
    from dataclasses import replace
    rows=sample()
    identity=CARD
    if change=="mixed":
        rows[3]=replace(rows[3],dish="Фриэнтри")
    elif change=="entry_tie":
        rows[3]=replace(rows[3],time=rows[0].time)
    elif change=="finish_tie":
        rows[5]=replace(rows[5],time=rows[2].time)
    else:
        identity="9000000002"
    with pytest.raises(ValueError):
        propose_resumed_session(rows,identity,START,END,123,"Подтверждено возобновление игры")

@pytest.fixture
def archived_session(tmp_path):
    from dataclasses import asdict
    from ops_agent.jackclub.archive import Archive
    from ops_agent.jackclub.engine import digest
    rows=sample()
    result=calculate(rows,Rules("1","Synthetic","Synthetic","v2","test",2,123,"bounty"),START,END,[CARD],include_missing_card=True)
    archive=Archive(tmp_path/"private")
    artifact,fh=archive.save(result,{},rows,[CARD])
    p={"tid":1,"revision":2,"artifact":artifact,"file_hash":fh,"start":START.isoformat(),"end":END.isoformat(),
       "source_events_hash":digest([asdict(e) for e in rows])}
    pair=[n for n,i in enumerate(result.issues,1) if i.code in ("entry_count","finish_count")]
    return archive,p,pair,result


def test_report_bound_proposal_keeps_unknown_issue_open(archived_session):
    from ops_agent.jackclub.corrections import propose_report_session
    archive,p,pair,result=archived_session
    original=copy.deepcopy(p)
    proposal=propose_report_session(archive,p,2,p["artifact"],pair,123,"Подтверждено возобновление игры")
    assert proposal==patch()
    assert p==original
    assert archive.load(p["artifact"])[0].fingerprint()==result.fingerprint()


@pytest.mark.parametrize("change",["revision","artifact","file_hash","source_events_hash","other_issue","same_issue","actor","corrections"])
def test_report_bound_proposal_rejects_invalid_context(archived_session,change):
    from ops_agent.jackclub.corrections import propose_report_session
    archive,p,pair,result=archived_session
    revision=2
    artifact=p["artifact"]
    actor=123
    if change=="revision":
        revision=1
    elif change=="artifact":
        artifact="0"*64
    elif change=="file_hash":
        p["file_hash"]="0"*64
    elif change=="source_events_hash":
        p["source_events_hash"]="0"*64
    elif change=="other_issue":
        pair=[pair[0],next(n for n,i in enumerate(result.issues,1) if i.code=="missing_card")]
    elif change=="same_issue":
        pair=[pair[0],pair[0]]
    elif change=="actor":
        actor=0
    else:
        p["corrections"]=[patch()]
    with pytest.raises(ValueError):
        propose_report_session(archive,p,revision,artifact,pair,actor,"Подтверждено возобновление игры")


@pytest.mark.parametrize("actor",[123,456])
def test_confirmed_session_enters_existing_worker_once(archived_session,monkeypatch,actor):
    import sqlite3
    import json
    from types import SimpleNamespace
    from unittest.mock import Mock
    from ops_agent.jackclub.desk import ClubDesk
    from ops_agent.jackclub.engine import digest
    from dataclasses import asdict
    from ops_agent.jackclub.rating_worker import ensure_schema,run_one
    archive,p,pair,_=archived_session
    p.update(tables=2,title="Synthetic",raw_events_hash=digest([asdict(e) for e in sample()]))
    desk=ClubDesk.__new__(ClubDesk)
    desk.db=sqlite3.connect(":memory:")
    desk.db.row_factory=sqlite3.Row
    desk.db.executescript("""
        CREATE TABLE jc_jobs(id INTEGER PRIMARY KEY,kind TEXT,state TEXT,payload TEXT);
        CREATE TABLE jc_audit(job_id INTEGER,actor INTEGER,action TEXT);
    """)
    ensure_schema(desk.db)
    desk.db.execute("INSERT INTO jc_jobs VALUES(1,'rating','blocked',?)",(json.dumps(p),))
    desk.s=SimpleNamespace(owner_user_id=456)
    desk.artem=123
    desk.reviewers={123,456,789}
    desk.staff=-100
    desk.archive=Mock(return_value=archive)
    desk.queue=Mock()
    desk.ask_tables=Mock()
    monkeypatch.setenv("HJOPS_RATING_WORKER_ENABLED","true")
    with desk.db:
        with pytest.raises(ValueError):
            desk.accept_report_session(1,2,p["artifact"],pair,789,"Подтверждено возобновление игры")
        desk.accept_report_session(1,2,p["artifact"],pair,actor,"Подтверждено возобновление игры")
        with pytest.raises(ValueError):
            desk.accept_report_session(1,2,p["artifact"],pair,actor,"Подтверждено возобновление игры")
    _,state,queued=desk.get(1)
    assert state=="calculating"
    assert queued["session_recalc"]["tables_actor"]==123
    assert queued["session_recalc"]["patch"]["actor"]==actor
    assert desk.db.execute("SELECT COUNT(*) FROM jc_rating_work").fetchone()[0]==1
    desk.compute_rating=Mock(side_effect=ValueError("source changed"))
    assert run_one(desk,Mock())
    assert desk.get(1)==("rating","blocked",p)
    desk.ask_tables.assert_not_called()
    assert not run_one(desk,Mock())


def test_session_calculation_preserves_original_table_approval(archived_session,monkeypatch):
    from dataclasses import asdict
    from unittest.mock import Mock
    from ops_agent.jackclub.desk import ClubDesk
    from ops_agent.jackclub.engine import digest
    archive,p,_,_=archived_session
    rows=sample()
    raw_hash=digest([asdict(e) for e in rows])
    rule_hash=digest({"title":"Synthetic","description":"Synthetic"})
    p.update(title="Synthetic",description="Synthetic",source_rule_hash=rule_hash,tables=2,
             mechanics={"knockout_mode":"bounty","bounty_multiplier":1,"rating_multiplier":"1"},
             session_recalc={"patch":dict(patch(),actor=456),"raw_hash":raw_hash,"tables_actor":123})
    read=Mock()
    read.get.return_value={"item":{"title":"Synthetic","general_rules":"Synthetic","features":[]}}
    monkeypatch.setattr("ops_agent.jackclub.desk.clients",lambda:(read,None))
    monkeypatch.setattr("ops_agent.jackclub.desk.source",lambda *args:({"items":[]},rows))
    monkeypatch.setattr("ops_agent.jackclub.desk.roster",lambda read:[CARD])
    monkeypatch.setattr("ops_agent.jackclub.desk.rating_writer",lambda:None)
    desk=ClubDesk.__new__(ClubDesk)
    desk.db=None  # Isolated engine test, without the live OPS source binding.
    desk.archive=Mock(return_value=archive)
    changed=copy.deepcopy(p)
    changed["session_recalc"]["raw_hash"]="0"*64
    with pytest.raises(ValueError):
        desk.compute_rating(1,changed,456,2)
    new,result=desk.compute_rating(1,p,456,2)
    assert result.rules.tables_confirmed_by==123
    assert result.players[0].quantities[:4]==(D(1),D(0),D(4),D(0))
    assert {i.code for i in result.issues if i.blocking}=={"missing_card","missing_card_session_incomplete"}
    assert new["revision"]==3
    assert "session_recalc" not in new
    assert new["corrections"][0]["actor"]==456
    assert archive.load(new["artifact"])[0].fingerprint()==result.fingerprint()

@pytest.mark.parametrize("actor,mode",[
    (123,"valid"),(456,"valid"),(789,"unauthorized"),(456,"stale"),
    (123,"missing_reply"),(456,"wrong_chat"),(123,"forwarded"),
    (456,"duplicate"),(456,"no_confirmation"),
])
def test_private_session_clarification_receipt(archived_session,actor,mode):
    import json
    import sqlite3
    from types import SimpleNamespace
    from unittest.mock import Mock
    from ops_agent.jackclub.desk import ClubDesk

    _,p,pair,_=archived_session
    desk=ClubDesk.__new__(ClubDesk)
    desk.cfg=True
    desk.s=SimpleNamespace(owner_user_id=456,sending_enabled=True)
    desk.artem=123
    desk.db=sqlite3.connect(":memory:")
    desk.db.row_factory=sqlite3.Row
    desk.db.executescript("""
        CREATE TABLE jc_jobs(id INTEGER PRIMARY KEY,kind TEXT,state TEXT,payload TEXT);
        CREATE TABLE jc_documents(outgoing_id INTEGER,target INTEGER,artifact TEXT,file_hash TEXT);
        CREATE TABLE outgoing(id INTEGER PRIMARY KEY,target_chat_id INTEGER,sent_message_id INTEGER,
                              sent_at TEXT,event_key TEXT);
    """)
    desk.db.execute("INSERT INTO jc_jobs VALUES(1,'rating','blocked',?)",(json.dumps(p),))
    revision=1 if mode=="stale" else 2
    desk.db.execute("INSERT INTO outgoing VALUES(1,?,9,'2026-12-05',?)",
                    (actor,f"jc:doc:1:{revision}:{actor}"))
    desk.db.execute("INSERT INTO jc_documents VALUES(1,?,?,?)",
                    (actor,p["artifact"],p["file_hash"]))
    desk.store=Mock()
    desk.store.record_update.return_value=mode!="duplicate"
    desk.accept_report_session=Mock()
    desk.queue=Mock()
    chat=actor+1 if mode=="wrong_chat" else actor
    message={"chat":{"id":chat,"type":"private"},"from":{"id":actor,"is_bot":False},
             "reply_to_message":{"message_id":9}}
    if mode=="missing_reply":
        message.pop("reply_to_message")
    if mode=="forwarded":
        message["forward_origin"]={"type":"hidden_user"}
    text=f"Подтверждаю: вопросы {pair[0]} и {pair[1]} — один игрок продолжил игру."
    if mode=="no_confirmation":
        text=text.replace("Подтверждаю: ","")
    handled=desk.handle_session_clarification(10,message,chat,actor,text)
    if mode=="valid":
        assert handled
        desk.accept_report_session.assert_called_once_with(1,2,p["artifact"],pair,actor,text)
        assert desk.queue.call_args.args[0]=="session-clarification-accepted:10"
    else:
        desk.accept_report_session.assert_not_called()
        if mode in ("stale","missing_reply"):
            assert handled
            assert desk.queue.call_args.args[0]=="session-clarification-refused:10"
        elif mode=="duplicate":
            assert handled
            desk.queue.assert_not_called()
        else:
            assert not handled
            desk.store.record_update.assert_not_called()

