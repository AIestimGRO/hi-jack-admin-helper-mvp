"""Semantic resolution regression: synthetic rows, no network/production."""
from dataclasses import asdict,replace
from datetime import datetime,timedelta,timezone
from decimal import Decimal
import pytest
from ops_agent.jackclub.archive import Archive
from ops_agent.jackclub.engine import Event,Rules,calculate,digest
from ops_agent.jackclub.corrections import apply_corrections
from ops_agent.jackclub.resolution import resolution
from ops_agent.owner_report_context import details

CARD="9000000001"
OTHER="9000000002"
START=datetime(2026,12,12,16,tzinfo=timezone.utc)
END=START+timedelta(hours=10)

@pytest.fixture
def case(tmp_path):
    def row(order,dish,minute,sid,identity="",name="",comment=""):
        return Event(order,dish,START+timedelta(minutes=minute),Decimal(1),identity,name,comment,sid)
    rows=[row("a","Энтри",1,"a1",CARD,"Synthetic A"),row("a","Финишгейм",20,"a2",CARD,"Synthetic A"),
          row("b","Энтри",25,"b1",comment="пересадка"),row("b","Реэнтри",30,"b2"),row("b","Финишгейм",40,"b3"),
          row("c","Энтри",2,"c1",OTHER,"Synthetic B"),row("c","Финишгейм",50,"c2",OTHER,"Synthetic B")]
    rules=Rules("132","Synthetic","Synthetic","v3","test",2,123,"bounty",bank_base=5000,prize_places=10)
    old=calculate(rows,rules,START,END,[CARD,OTHER])
    archive=Archive(tmp_path/"private")
    artifact,fh=archive.save(old,{},rows,[CARD,OTHER])
    p={"tid":132,"revision":3,"artifact":artifact,"file_hash":fh,"source_events_hash":digest([asdict(e) for e in rows])}
    issue=next(n for n,i in enumerate(old.issues,1) if i.code=="missing_card")
    ref=next(f"P{n}" for n,x in enumerate(old.players,1) if x.card==CARD)
    selection={"kind":"link_missing_order","issues":[issue],"player_ref":ref}
    return archive,p,rows,old,selection

def test_link_preserves_all_rows_and_leaves_duplicate_entry_for_clarification(case):
    archive,p,rows,old,selection=case
    preview,patches=resolution(archive,p,[selection],123)
    adjusted,notes=apply_corrections(rows,patches,START,END)
    assert len(adjusted)==len(rows)
    assert all(e.card==CARD for e in adjusted if e.order=="b")
    assert all(not e.card for e in rows if e.order=="b")
    assert {i["code"] for i in preview["publication_blockers"]}=={"entry_count","finish_count"}
    assert not preview["publication_ready"]
    assert archive.load(p["artifact"])[0].fingerprint()==old.fingerprint()
    assert notes[0].code=="manual_correction"

@pytest.mark.parametrize("classification,entry_count",[("repeat_entry",Decimal(2)),("duplicate_entry",Decimal(1))])
def test_explicit_link_and_entry_classification(case,classification,entry_count):
    archive,p,rows,old,selection=case
    preview,patches=resolution(archive,p,[{**selection,"entry_treatment":classification}],123)
    adjusted,notes=apply_corrections(rows,patches,START,END)
    result=calculate(adjusted,old.rules,START,END,[CARD,OTHER],source_issues=notes)
    player=next(x for x in result.players if x.card==CARD)
    assert player.quantities[0]==1 and player.quantities[2]==entry_count
    assert player.finish==START+timedelta(minutes=40)
    assert len(result.players)==2 and preview["publication_ready"]
    assert not preview["publication_performed"]

@pytest.mark.parametrize("change",["bad_ref","wrong_issue","source_change","wrong_classification"])
def test_invalid_link_is_rejected(case,change):
    archive,p,rows,old,selection=case
    if change=="bad_ref":
        selection["player_ref"]="P9999"
    if change=="wrong_issue":
        selection["issues"]=[999]
    if change=="source_change":
        p["source_events_hash"]="changed"
    if change=="wrong_classification":
        selection["entry_treatment"]="guess"
    with pytest.raises(ValueError):
        resolution(archive,p,[selection],123)

def test_replay_rejects_existing_identity_and_changed_source(case):
    archive,p,rows,old,selection=case
    _,patches=resolution(archive,p,[selection],123)
    with pytest.raises(ValueError):
        apply_corrections([replace(e,card=OTHER) if e.order=="b" else e for e in rows],patches,START,END)
    with pytest.raises(ValueError):
        apply_corrections([e for e in rows if e.source_id!="b2"],patches,START,END)

def test_missing_order_evidence_reports_comment_without_leaking_text(case):
    archive,p,rows,old,selection=case
    _,snapshot=archive.load(p["artifact"])
    item=next(i for i in details(old,snapshot) if i["code"]=="missing_card")
    assert "комментарий есть" in item["detail"] and "пересадка" not in item["detail"]
    assert "Реэнтри ×1" in item["detail"]

def test_private_caption_displays_comment_and_exact_question(case):
    from ops_agent.owner_report_context import private_order_text
    archive,p,rows,old,selection=case
    _,snapshot=archive.load(p["artifact"])
    text=private_order_text(old,snapshot)
    assert "Комментарий: пересадка" in text
    assert "заказ b" in text and "Игровые строки (3)" in text
    assert "Ответь своими словами" in text
    assert "Открыт: не передано" in text


@pytest.fixture
def fact_env(case,monkeypatch):
    import json
    import sqlite3
    from types import SimpleNamespace
    from unittest.mock import Mock
    from ops_agent.jackclub import report_facts as facts
    from ops_agent.jackclub.desk import ClubDesk
    from ops_agent.jackclub.rating_worker import ensure_schema
    archive,p,rows,old,selection=case
    p.update(raw_events_hash=p["source_events_hash"],tables=2,title="Synthetic")
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    db.executescript("""
        CREATE TABLE jc_jobs(id INTEGER PRIMARY KEY,kind TEXT,state TEXT,payload TEXT);
        CREATE TABLE jc_documents(outgoing_id INTEGER PRIMARY KEY,target INTEGER,artifact TEXT,file_hash TEXT);
        CREATE TABLE jc_audit(job_id INTEGER,actor INTEGER,action TEXT);
        CREATE TABLE outgoing(id INTEGER PRIMARY KEY,target_chat_id INTEGER,sent_message_id INTEGER,
                              sent_at TEXT,event_key TEXT,text TEXT);
    """)
    ensure_schema(db)
    desk=ClubDesk.__new__(ClubDesk)
    desk.db=db
    desk.cfg=True
    desk.s=SimpleNamespace(owner_user_id=101,sending_enabled=True,ai_enabled=True)
    desk.artem=102
    desk.staff=-100
    desk.reviewers={101,102,123}
    desk.store=SimpleNamespace(conn=db,record_update=Mock(return_value=True))
    desk.archive=Mock(return_value=archive)
    desk.queue=Mock()
    db.execute("INSERT INTO jc_jobs VALUES(1,'rating','blocked',?)",(json.dumps(p),))
    for actor in (101,102):
        db.execute("INSERT INTO outgoing VALUES(?,?,77,CURRENT_TIMESTAMP,?,'test report')",
                   (actor,actor,f"jc:doc:1:3:{actor}"))
        db.execute("INSERT INTO jc_documents VALUES(?,?,?,?)",(actor,actor,p["artifact"],p["file_hash"]))
    db.commit()
    monkeypatch.setattr(facts.models,"enabled",lambda:True)
    monkeypatch.setattr(facts.models,"write_allowed",lambda name:True)
    monkeypatch.setattr(facts.models,"catalog",lambda:{"standard":SimpleNamespace(model="mock")})
    monkeypatch.setattr(facts.models,"kwargs",lambda profile,**kwargs:kwargs)
    monkeypatch.setattr(facts.models,"limit",lambda:100000)
    monkeypatch.setenv("HJOPS_RATING_WORKER_ENABLED","true")
    read=Mock()
    read.pages.return_value=[{"phone":CARD,"nickname":"Synthetic A","is_active":True},
                             {"phone":OTHER,"nickname":"Synthetic B","is_active":True}]
    monkeypatch.setattr("ops_agent.jackclub.desk.clients",lambda:(Mock(**{"pages.return_value":[]}),None))
    tools=SimpleNamespace(domain=lambda:SimpleNamespace(jackclub=desk),read_client=lambda:read)
    client=Mock()
    client.with_options.return_value=client
    yield facts,desk,tools,client,selection
    db.close()

@pytest.mark.parametrize("actor",[101,102])
def test_report_reply_uses_one_model_call_and_queues_local_recalc(fact_env,actor,monkeypatch):
    import json
    from types import SimpleNamespace
    from unittest.mock import Mock
    from contextlib import contextmanager
    facts,desk,tools,client,selection=fact_env
    scopes=[]
    original_scope=facts.api_budget.mission_scope
    @contextmanager
    def scope(key,limit):
        scopes.append((key,limit))
        with original_scope(key,limit):
            yield
    monkeypatch.setattr(facts.api_budget,"mission_scope",scope)
    text="Это был Synthetic A, второй вход пробили ошибочно."
    msg={"chat":{"type":"private","id":actor},"from":{"id":actor,"is_bot":False},
         "reply_to_message":{"message_id":77}}
    client.responses.create.return_value=SimpleNamespace(model="mock-returned",
        usage=SimpleNamespace(input_tokens=42,output_tokens=17,total_tokens=59),
        output_text=json.dumps({"action":"resolve","question":"",
        "facts":[{"kind":"link","issues":selection["issues"],"name":"Synthetic A","place":0,
                  "entry_treatment":"duplicate_entry","quote":text}]}))
    assert facts.capture(desk,20,msg,actor,actor,text)
    assert facts.run_one(desk.store,tools,Mock(),client)
    client.responses.create.assert_called_once()
    assert scopes==[("report-fact:1:3",100000)]
    work=desk.db.execute("SELECT kind,actor,status FROM jc_rating_work").fetchall()
    assert [tuple(r) for r in work]==[("prepare",actor,"pending")]
    assert desk.get(1)[1]=="calculating"
    record=desk.db.execute("SELECT status,decision FROM jc_report_facts").fetchone()
    assert record["status"]=="applied"
    audit=json.loads(record["decision"])
    assert audit["model"]=="mock-returned" and audit["requested_model"]=="mock"
    assert audit["usage"]=={"input_tokens":42,"output_tokens":17,"total_tokens":59}
    assert audit["selections"][0]["entry_treatment"]=="duplicate_entry"
    assert not facts.run_one(desk.store,tools,Mock(),client)

def test_report_reply_permissions_and_stale_binding(fact_env):
    from unittest.mock import Mock
    facts,desk,tools,client,selection=fact_env
    msg={"chat":{"type":"group","id":102},"from":{"id":102},"reply_to_message":{"message_id":77}}
    assert not facts.capture(desk,21,msg,102,102,"Это Synthetic A")
    msg["chat"]["type"]="private"
    assert facts.capture(desk,22,msg,102,102,"Это Synthetic A")
    desk.db.execute("UPDATE jc_jobs SET state='owner' WHERE id=1")
    desk.db.commit()
    assert facts.run_one(desk.store,tools,Mock(),client)
    client.responses.create.assert_not_called()
    assert desk.db.execute("SELECT COUNT(*) FROM jc_rating_work").fetchone()[0]==0

def test_registered_missing_participant_is_not_a_session_merge(case,tmp_path):
    from ops_agent.jackclub.report_facts import resolve_identity
    archive,p,rows,old,selection=case
    third="9000000003"
    roster=[CARD,OTHER,third]
    new=calculate(rows,old.rules,START,END,roster)
    archive2=Archive(tmp_path/"second")
    artifact,fh=archive2.save(new,{},rows,roster)
    p.update(artifact=artifact,file_hash=fh)
    _,snapshot=archive2.load(artifact)
    ref=resolve_identity(new,snapshot,[{"phone":third,"nickname":"Synthetic C","is_active":True}],"Synthetic C")
    assert ref=={"player_ref":"R3","place":None}
    preview,patches=resolution(archive2,p,[{**selection,"player_ref":ref["player_ref"]}],101)
    assert patches[0]["kind"]=="identify_missing_order"
    assert preview["players"]==3 and preview["publication_ready"]
    assert preview["importable_players"]==3


def test_semantic_resolution_requires_human_grounding(case):
    from ops_agent.jackclub.report_facts import selections
    archive,p,rows,old,selection=case
    issue=selection["issues"][0]
    def decision(statement,*,kind="link",name="Synthetic A",place=0,treatment="none",quote=None,issues=None):
        return {"action":"resolve","facts":[{"kind":kind,"issues":issues or [issue],"name":name,
                "place":place,"entry_treatment":treatment,"quote":quote or statement}]}
    row={"utterance":"Это был тот же человек, да, Synthetic A.","history":"[]"}
    good=decision(row["utterance"])
    assert selections(good,row,old,archive.load(p["artifact"])[1],[]) [0]["player_ref"].startswith("P")
    invented_place=decision("это тот же игрок",name="",place=old.players[0].place,quote="это тот же игрок")
    with pytest.raises(ValueError):
        selections(invented_place,{"utterance":"это тот же игрок","history":"[]"},old,archive.load(p["artifact"])[1],[])
    asked_name=decision("Это Synthetic A?",quote="Synthetic A")
    with pytest.raises(ValueError):
        selections(asked_name,{"utterance":"Это Synthetic A?","history":"[]"},old,archive.load(p["artifact"])[1],[])
    asked_place=decision("Он на втором месте?",name="",place=2,quote="на втором месте")
    with pytest.raises(ValueError):
        selections(asked_place,{"utterance":"Он на втором месте?","history":"[]"},old,archive.load(p["artifact"])[1],[])
    asked_duplicate=decision("Это технический дубль?",treatment="duplicate_entry",quote="технический дубль")
    with pytest.raises(ValueError):
        selections(asked_duplicate,{"utterance":"Это технический дубль?","history":"[]"},old,archive.load(p["artifact"])[1],[])
    uncertain=decision("Synthetic A",quote="да, это он")
    with pytest.raises(ValueError):
        selections(uncertain,{"utterance":"Да, это он, но не уверен","history":"[{\"statement\":\"Synthetic A\"}]"},
                   old,archive.load(p["artifact"])[1],[])
    with pytest.raises(ValueError):
        selections(decision(row["utterance"],treatment="duplicate_entry"),row,old,archive.load(p["artifact"])[1],[])
    grounded=decision("Synthetic A, Entry пробили ошибочно — это технический дубль.",
                      treatment="duplicate_entry",quote="Entry пробили ошибочно — это технический дубль.")
    assert selections(grounded,{"utterance":"Synthetic A, "+grounded["facts"][0]["quote"],"history":"[]"},
                      old,archive.load(p["artifact"])[1],[])[0]["entry_treatment"]=="duplicate_entry"
    separate=decision("это другой человек",kind="separate",name="",quote="это другой человек")
    with pytest.raises(ValueError):
        selections(separate,{"utterance":"это другой человек","history":"[]"},old,archive.load(p["artifact"])[1],[])
    missing_card_only=decision("это отдельный игрок, у него нет карты",kind="separate",
                                name="",quote="это отдельный игрок, у него нет карты")
    with pytest.raises(ValueError):
        selections(missing_card_only,{"utterance":"это отдельный игрок, у него нет карты","history":"[]"},
                   old,archive.load(p["artifact"])[1],[])
    separate=decision("это отдельный игрок, у него нет профиля в Mini App",kind="separate",
                      name="",quote="это отдельный игрок, у него нет профиля в Mini App")
    assert selections(separate,{"utterance":separate["facts"][0]["quote"],"history":"[]"},
                      old,archive.load(p["artifact"])[1],[])[0]["kind"]=="unlinked_participant"

@pytest.mark.parametrize("text,place",[
    ("Он на втором месте",2),("Место № 3",3),("Пятое место в рейтинге",5),("на 7-м месте",7)
])
def test_explicit_place_supports_natural_russian_ordinals(text,place):
    from ops_agent.jackclub.report_facts import _explicit_place
    assert _explicit_place(text,place)


def test_report_other_action_skips_second_route_call(fact_env):
    import json
    from types import SimpleNamespace
    from unittest.mock import Mock
    facts,desk,tools,client,_=fact_env
    text="Проверь складские остатки"
    msg={"chat":{"type":"private","id":101},"from":{"id":101,"is_bot":False},
         "reply_to_message":{"message_id":77}}
    client.responses.create.return_value=SimpleNamespace(model="mock",
        usage=SimpleNamespace(input_tokens=20,output_tokens=8,total_tokens=28),
        output_text=json.dumps({"action":"other","question":"","facts":[]}))
    assert facts.capture(desk,40,msg,101,101,text)
    mission=Mock()
    mission.row.return_value={"status":"route"}
    assert facts.run_one(desk.store,tools,mission,client)
    mission.admit.assert_called_once_with(40,text)
    mission.set.assert_called_once()
    args,kwargs=mission.set.call_args
    assert args[:2]==(40,"plan")
    assert kwargs["tier"]=="fast" and kwargs["recommended"]=="fast"
    assert json.loads(kwargs["context"])[0]["tournament_id"]==126
    assert desk.db.execute("SELECT status FROM jc_report_facts WHERE id=40").fetchone()[0]=="routed"
