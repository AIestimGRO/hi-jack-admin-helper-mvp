"""Integrated regression for the owner-only JACK8 rating release."""
import json
import sqlite3
from dataclasses import asdict,replace
from datetime import timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from ops_agent.jackclub.archive import Archive
from ops_agent.jackclub.engine import Event,Rules,calculate,digest,import_rows
from ops_agent.jackclub.resolution import resolution
from ops_agent.jackclub.resolution_dialogue import handle
from ops_agent.jackclub.workflow import ReviewStore
from test_jack7_session_resolution import sample,CARD,START,END

OWNER=456
OTHER="9000000002"

@pytest.fixture
def case(tmp_path):
    rows=[replace(e,name="Dmitry Test") if e.card==CARD else e for e in sample()]
    rows[4]=replace(rows[4],quantity=D(1))
    rows[5]=replace(rows[5],time=START+timedelta(hours=6,minutes=17,seconds=4))
    rows.extend([Event("b","Баунти грин 1",START+timedelta(minutes=55),D(3),CARD,source_id="bounty"),
                 Event("c","Финишгейм",START+timedelta(hours=7),D(1),source_id="unknown-finish"),
                 Event("d","Энтри",START+timedelta(minutes=2),D(1),OTHER,source_id="other-entry"),
                 Event("d","Финишгейм",START+timedelta(hours=8),D(1),OTHER,source_id="other-finish")])
    rules=Rules("126","HI ROLLERS","Synthetic","v8","test",3,OWNER,"bounty",bank_base=10000,prize_places=10)
    old=calculate(rows,rules,START,END,[CARD,OTHER])
    archive=Archive(tmp_path/"private")
    artifact,fh=archive.save(old,{},rows,[CARD,OTHER])
    p={"tid":126,"title":"HI ROLLERS","revision":2,"artifact":artifact,"file_hash":fh,
       "start":START.isoformat(),"end":END.isoformat(),"source_events_hash":digest([asdict(e) for e in rows])}
    pair=[n for n,i in enumerate(old.issues,1) if i.code in ("entry_count","finish_count")]
    unknown=next(n for n,i in enumerate(old.issues,1) if i.code=="missing_card")
    choices=[{"kind":"repeat_entry","issues":pair},{"kind":"unlinked_participant","issues":[unknown]}]
    return archive,p,choices,rows,rules

def test_full_calculation_and_import(case):
    from ops_agent.jackclub.corrections import apply_corrections
    archive,p,choices,rows,rules=case
    preview,patches=resolution(archive,p,choices,OWNER)
    assert preview["players"]==3 and preview["importable_players"]==2
    assert preview["bank"]==10700 and preview["ready"]
    player=next(x for x in preview["affected_players"] if x["importable"])
    assert player["gaming_quantities"]["энтри"]=="1"
    assert player["gaming_quantities"]["реэнтри"]=="4"
    assert player["bounty"]["грин"]=="3"
    assert player["place"]==3
    assert player["finish_msk"][11:19]=="01:17:04"
    adjusted,notes=apply_corrections(rows,patches,START,END)
    result=calculate(adjusted,rules,START,END,[CARD,OTHER],source_issues=notes)
    imported=import_rows(result)
    assert len(imported)==2
    assert all(set(r)=={"Phone","ИГР Рейт","ИГР Кил","Место"} for r in imported)
    assert imported[0]=={"Phone":"7"+OTHER,"ИГР Рейт":3210,"ИГР Кил":0,"Место":1}
    assert imported[1]=={"Phone":"7"+CARD,"ИГР Рейт":1680,"ИГР Кил":3,"Место":2}
    assert result.players[1].place==2 and result.players[2].place==3
    assert result.players[0].share==D(30)
    assert result.players[2].share==D(15)
    assert calculate(adjusted,replace(rules,bank_base=5000),START,END,[CARD,OTHER],source_issues=notes).bank==5700
    with pytest.raises(ValueError):
        resolution(archive,dict(p,source_events_hash="0"*64),choices,OWNER)

def test_owner_only_approval(case,tmp_path):
    from ops_agent.jackclub.corrections import apply_corrections
    archive,p,choices,rows,rules=case
    _,patches=resolution(archive,p,choices,OWNER)
    adjusted,notes=apply_corrections(rows,patches,START,END)
    result=calculate(adjusted,rules,START,END,[CARD,OTHER],source_issues=notes)
    review=ReviewStore(tmp_path/"review.sqlite",123,OWNER)
    fh="a"*64
    review.submit_owner(result,fh)
    with pytest.raises(ValueError):
        review.decide_owner("126",result.fingerprint(),fh,123,True)
    with pytest.raises(ValueError):
        review.owner_payload(result,fh)
    review.decide_owner("126",result.fingerprint(),fh,OWNER,True)
    assert review.owner_payload(result,fh)["rows"]==import_rows(result)
    assert all(set(r)=={"Phone","ИГР Рейт","ИГР Кил","Место"} for r in import_rows(result))

def test_owner_conversation_preserves_classification_and_unlinked_fact(case):
    archive,p,choices,_,_=case
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    db.executescript("""
      CREATE TABLE jc_jobs(id INTEGER PRIMARY KEY,kind TEXT,state TEXT,payload TEXT);
      CREATE TABLE jc_documents(outgoing_id INTEGER PRIMARY KEY,target INTEGER,artifact TEXT,file_hash TEXT);
      CREATE TABLE outgoing(id INTEGER PRIMARY KEY,target_chat_id INTEGER,sent_message_id INTEGER,sent_at TEXT,event_key TEXT);
    """)
    db.execute("INSERT INTO jc_jobs VALUES(1,'rating','blocked',?)",(json.dumps(p),))
    db.execute("INSERT INTO outgoing VALUES(1,456,90,datetime('now'),'jc:doc:1:2:456')")
    db.execute("INSERT INTO jc_documents VALUES(1,456,?,?)",(p["artifact"],p["file_hash"]))
    desk=SimpleNamespace(cfg=True,s=SimpleNamespace(owner_user_id=OWNER,sending_enabled=True),artem=123,db=db,
        archive=Mock(return_value=archive),store=Mock(),get=Mock(return_value=("rating","blocked",p)),
        accept_report_resolution=Mock(return_value="calculating"))
    sent=[]
    def queue(key,target,text):
        sent.append(text)
        db.execute("INSERT INTO outgoing(target_chat_id,sent_message_id,sent_at,event_key) VALUES(?,?,datetime('now'),?)",(target,90+len(sent),"jc:"+key))
    desk.queue=queue
    desk.store.record_update.return_value=True
    def msg(n,text,reply=None,actor=OWNER):
        m={"chat":{"type":"private","id":actor},"from":{"id":actor,"is_bot":False}}
        if reply is not None:
            m["reply_to_message"]={"message_id":reply}
        return handle(desk,n,m,actor,actor,text)
    assert msg(1,"Джек, по поводу Димы на турнире HI, ROLLERS! №126. Ему закрыли первый счёт, но потом он продолжил играть и ему открыли новый. По факту это одна игровая сессия. Как нам правильно учесть это при расчёте рейтинга?")
    assert "3 Re-entry" in sent[-1] and "реальный повторный вход — 4" in sent[-1]
    assert msg(2,"давай тогда заказ без корректной привязки к игроку просто проигнорируем ничего страшного. При таком раскладе у Димы сколько ритории в итоге")
    assert "учитывается в банке и местах" in sent[-1]
    assert msg(3,"Был повторный вход")
    assert "Entry: 1; Re-entry: 4" in sent[-1] and "грин 3" in sent[-1]
    desk.accept_report_resolution.assert_not_called()
    assert not msg(4,"Пересчитай рейтинг",actor=123)
    assert msg(5,"Пересчитай рейтинг")
    desk.accept_report_resolution.assert_called_once()
    selected=desk.accept_report_resolution.call_args.args[2]
    assert {s["kind"] for s in selected}=={"repeat_entry","unlinked_participant"}
    assert msg(6,"Пересчитай рейтинг",reply=93)
    assert desk.accept_report_resolution.call_count==1

def test_unlinked_winner_gets_no_import_and_registered_players_keep_earned_points(case):
    from ops_agent.jackclub.corrections import apply_corrections
    _,_,choices,rows,rules=case
    # Fresh independent scenario: the unlinked player finishes after both registered players.
    from ops_agent.jackclub.corrections import propose_resumed_session
    rows=[replace(e,time=START+timedelta(hours=9)) if e.source_id=="unknown-finish" else e for e in rows]
    patches=[propose_resumed_session(rows,CARD,START,END,OWNER,"Confirmed paid re-entry",reentry_ids=["e2"]),
        {"kind":"unlinked_participant","target":"c","fields":{"source_ids":["unknown","unknown-finish"]},"actor":OWNER,"reason":"Include unregistered participant in rating calculation"}]
    adjusted,notes=apply_corrections(rows,patches,START,END)
    result=calculate(adjusted,rules,START,END,[CARD,OTHER],source_issues=notes)
    assert result.ready and result.bank==10700
    assert result.players[0].card=="unlinked:c"
    assert result.players[0].place==1
    assert import_rows(result)==({"Phone":"7"+OTHER,"ИГР Рейт":2140,"ИГР Кил":0,"Место":2},
                                {"Phone":"7"+CARD,"ИГР Рейт":1680,"ИГР Кил":3,"Место":3})
