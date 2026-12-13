from dataclasses import asdict
from datetime import datetime,timedelta
from decimal import Decimal
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock,patch

import pytest

from ops_agent.jackclub.archive import Archive
from ops_agent.jackclub.engine import Event,Rules,MSK,calculate,digest,classify,FINISH
from ops_agent.jackclub.finish_order import parse_request,propose,verify_publication
from ops_agent.jackclub.desk import ClubDesk,outgoing_allowed
from ops_agent.jackclub.rating_worker import ensure_schema,enqueue,run_one,pending

START=datetime(2026,12,11,19,tzinfo=MSK)
END=START+timedelta(hours=12)
CARDS=[str(9000000000+i) for i in range(1,5)]


@pytest.fixture
def saved(tmp_path):
    rules=Rules("131","Synthetic","Synthetic","jc:8:1","fixture",2,456,"bounty",1,Decimal(1),5000,10)
    events=[]
    for i,identity in enumerate(CARDS):
        name=f"Player {i+1}"
        events.extend([
            Event(f"o{i}","Энтри",START,Decimal(1),identity,name,source_id=f"entry{i}"),
            Event(f"o{i}","Баунти грин 1",START+timedelta(minutes=1),Decimal(1),identity,name,source_id=f"bounty{i}"),
            Event(f"o{i}","Финишгейм",START+timedelta(hours=i+1),Decimal(1),identity,name,source_id=f"finish{i}"),
        ])
    old=calculate(events,rules,START,END,CARDS)
    assert old.ready
    archive=Archive(tmp_path/"archive")
    artifact,fh=archive.save(old,{"items":[]},events,CARDS,None,[],[])
    payload={"tid":131,"artifact":artifact,"file_hash":fh,"source_events_hash":digest([asdict(e) for e in events])}
    users=[{"phone":identity,"nickname":f"Nick {i+1}","is_active":True} for i,identity in enumerate(CARDS)]
    return archive,payload,old,events,users


def test_exact_relative_request_syntax():
    assert parse_request("/jc_finish_order 131 Nick 1 | Nick 3")== (131,"Nick 1","Nick 3")
    assert parse_request("Джек, порядок вылета: Nick 1 | Nick 3")== (None,"Nick 1","Nick 3")
    assert parse_request("Джек, «Nick 1» вылетел сразу после «Nick 3».")== (None,"Nick 1","Nick 3")
    assert parse_request("Джек, при внесении Finishgame допущена ошибка. «Nick 1» вылетел сразу после «Nick 3». Исправь порядок вылета и пересчитай рейтинг, сохранив остальные игровые позиции.")==(None,"Nick 1","Nick 3")
    assert parse_request("Кто вылетел первым?") is None


def test_move_later_shifts_intermediate_places_and_preserves_bank_and_raw_archive(saved):
    archive,p,old,events,users=saved
    _,new,patches=propose(archive,p,users,"Nick 1","Nick 3",456)
    assert [x.card for x in new.players]==[CARDS[3],CARDS[0],CARDS[2],CARDS[1]]
    assert new.bank==old.bank and all(x.kills==1 for x in new.players)
    assert {x["target"] for x in patches}=={"finish0","finish1","finish2"}
    assert all(x["kind"]=="event" and set(x["fields"])=={"time"} and x["actor"]==456 for x in patches)
    assert sorted(x.finish for x in new.players)==sorted(x.finish for x in old.players)
    assert archive.load(p["artifact"])[0].fingerprint()==old.fingerprint()
    assert all(classify(e.dish)[0]==FINISH for e in events if e.source_id in {x["target"] for x in patches})


def test_move_earlier_preserves_relative_order_of_others(saved):
    archive,p,old,_,users=saved
    _,new,_=propose(archive,p,users,"Player 4","Player 1",456)
    assert [x.card for x in new.players]==[CARDS[2],CARDS[1],CARDS[3],CARDS[0]]
    assert new.bank==old.bank


def test_ambiguous_names_stale_source_and_noop_fail_closed(saved):
    archive,p,_,_,users=saved
    users[1]["nickname"]="Nick 1"
    with pytest.raises(ValueError):
        propose(archive,p,users,"Nick 1","Nick 3",456)
    with pytest.raises(ValueError):
        propose(archive,dict(p,source_events_hash="stale"),users,"Player 1","Player 3",456)
    with pytest.raises(ValueError):
        propose(archive,p,users,"Player 2","Player 1",456)


def test_published_baseline_requires_exact_rows_and_no_unexpected_calculated_players():
    read=Mock()
    expected=[{"user_id":1,"points":100,"knockouts":2}]
    actual=[{"user_id":1,"points":100,"knockouts":2,"rankings_calculated":True},
            {"user_id":2,"points":0,"knockouts":0,"rankings_calculated":False}]
    read.pages.return_value=actual
    verify_publication(read,131,expected)
    actual[0]["points"]=101
    with pytest.raises(ValueError):
        verify_publication(read,131,expected)
    actual[0]["points"]=100
    actual[1]["rankings_calculated"]=True
    with pytest.raises(ValueError):
        verify_publication(read,131,expected)


def test_employee_copy_delivery_guard_after_owner_approval_and_revision_changes():
    db=sqlite3.connect(":memory:")
    db.execute("CREATE TABLE jc_jobs(id INTEGER,kind TEXT,state TEXT,payload TEXT)")
    db.execute("CREATE TABLE jc_documents(outgoing_id INTEGER,target INTEGER,artifact TEXT,file_hash TEXT)")
    p={"artifact":"artifact","file_hash":"hash","revision":2}
    db.execute("INSERT INTO jc_jobs VALUES(1,'rating','owner',?)",(json.dumps(p),))
    db.execute("INSERT INTO jc_documents VALUES(1,123,'artifact','hash')")
    settings=SimpleNamespace(owner_user_id=456,sending_enabled=True)
    store=SimpleNamespace(conn=db)
    row={"id":1,"target_chat_id":123,"event_key":"jc:doc:1:2:123:copy"}
    with patch("ops_agent.jackclub.desk.config",return_value=(-200,-100,123,{456})):
        assert outgoing_allowed(settings,store,row)
        assert not outgoing_allowed(settings,store,dict(row,event_key="jc:doc:1:2:123"))
        assert not outgoing_allowed(settings,store,dict(row,target_chat_id=-100))
        db.execute("UPDATE jc_jobs SET state='verified'")
        assert outgoing_allowed(settings,store,row)
        db.execute("UPDATE jc_jobs SET payload=?",(json.dumps(dict(p,revision=3)),))
        assert not outgoing_allowed(settings,store,row)


def test_verified_report_resend_to_employee_is_copy_only(saved):
    archive,p,_,_,_=saved
    p.update(revision=1,title="Synthetic")
    desk=ClubDesk.__new__(ClubDesk)
    desk.s=SimpleNamespace(owner_user_id=456)
    desk.artem=123
    desk.archive=lambda:archive
    desk.db=sqlite3.connect(":memory:")
    desk.db.execute("CREATE TABLE jc_jobs(id INTEGER,kind TEXT,state TEXT,payload TEXT)")
    desk.db.execute("INSERT INTO jc_jobs VALUES(8,'rating','verified',?)",(json.dumps(p),))
    desk.doc=Mock()
    desk.audit=Mock()
    desk.queue=Mock()
    desk.resend_excel(131,456,101,to_artem=True)
    assert desk.doc.call_args.args[2]==123 and desk.doc.call_args.args[4]==[]
    assert desk.doc.call_args.kwargs["informational"] is True
    desk.audit.assert_called_once_with(8,456,"excel_resend_to_employee")
    assert desk.db.execute("SELECT state,payload FROM jc_jobs").fetchone()==("verified",json.dumps(p))
    desk.doc.reset_mock()
    desk.resend_excel(131,123,102)
    assert desk.doc.call_args.args[2]==123 and desk.doc.call_args.args[4]==[]


def test_failed_owner_correction_restores_verified_state_and_does_not_publish():
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    ensure_schema(db)
    p={"tid":131,"title":"Synthetic","revision":1,"tables":2,"artifact":"artifact","file_hash":"hash",
       "raw_events_hash":"raw","write_receipt":{"revision":"previous"}}
    state={"state":"verified","payload":p.copy()}
    desk=SimpleNamespace(db=db,s=SimpleNamespace(owner_user_id=456),reviewers={123,456},artem=123,staff=-100,
        queue=Mock(),ask_tables=Mock(),compute_rating=Mock(side_effect=ValueError("drift")),finish_rating=Mock(),audit=Mock())
    desk.get=lambda i:("rating",state["state"],state["payload"].copy())
    desk.save=lambda i,st,data,actor:state.update(state=st,payload=data.copy())
    candidate=dict(p,finish_recalc={"prior_state":"verified","revision":1,"artifact":"artifact","file_hash":"hash","raw_hash":"raw"})
    with patch.dict("os.environ",{"HJOPS_RATING_WORKER_ENABLED":"true"}):
        with pytest.raises(ValueError):
            enqueue(desk,8,candidate,123,"prepare",tables=2)
        with db:
            assert enqueue(desk,8,candidate,456,"prepare",tables=2)
        assert pending(db,8)
        publisher=Mock()
        assert run_one(desk,publisher)
        publisher.publish_rating.assert_not_called()
        assert state=={"state":"verified","payload":p}
        assert not pending(db,8)


def test_replacement_preview_is_exact_delta_and_requires_prior_totals():
    from ops_agent.jackclub.finish_order import verify_replacement_preview
    baseline=[{"user_id":1,"points":100,"knockouts":2},{"user_id":2,"points":50,"knockouts":1}]
    preview={"preview_hash":"hash","rows":[{"user_id":1,"points":50,"knockouts":2},{"user_id":2,"points":100,"knockouts":1}],
             "delta":[{"user_id":1,"points_delta":-50,"knockouts_delta":0},{"user_id":2,"points_delta":50,"knockouts_delta":0}],
             "prior_user_totals":[{"user_id":i,"rating":500,"knockouts":10,"rating_initial":0,"knockouts_initial":0} for i in (1,2)]}
    verify_replacement_preview(preview,baseline)
    preview["delta"][1]["points_delta"]=100
    with pytest.raises(ValueError):
        verify_replacement_preview(preview,baseline)
    preview["delta"][1]["points_delta"]=50
    preview["prior_user_totals"].pop()
    with pytest.raises(ValueError):
        verify_replacement_preview(preview,baseline)


def test_owner_command_reserves_exact_verified_revision_and_rejects_stale_reply(saved,monkeypatch):
    archive,p,_,_,_=saved
    monkeypatch.setenv("HJOPS_RATING_WORKER_ENABLED","true")
    monkeypatch.setenv("HJOPS_OWNER_CONTROL_ENABLED","true")
    p.update(revision=1,title="Synthetic",tables=2,raw_events_hash="raw",write_wire={"key":"old"})
    desk=ClubDesk.__new__(ClubDesk)
    desk.s=SimpleNamespace(owner_user_id=456,sending_enabled=True)
    desk.artem=123
    desk.staff=-100
    desk.reviewers={123,456}
    desk.cfg=True
    desk.db=sqlite3.connect(":memory:")
    desk.db.row_factory=sqlite3.Row
    desk.db.execute("CREATE TABLE jc_jobs(id INTEGER,kind TEXT,state TEXT,payload TEXT)")
    desk.db.execute("CREATE TABLE jc_documents(outgoing_id INTEGER,target INTEGER,artifact TEXT,file_hash TEXT)")
    desk.db.execute("CREATE TABLE outgoing(id INTEGER,target_chat_id INTEGER,sent_message_id INTEGER,sent_at TEXT,event_key TEXT)")
    ensure_schema(desk.db)
    desk.db.execute("INSERT INTO jc_jobs VALUES(8,'rating','verified',?)",(json.dumps(p),))
    desk.db.execute("INSERT INTO jc_documents VALUES(1,456,?,?)",(p["artifact"],p["file_hash"]))
    desk.db.execute("INSERT INTO outgoing VALUES(1,456,10,'now','jc:doc:8:0:456')")
    desk.queue=Mock()
    desk.audit=Mock()
    desk.store=Mock()
    desk.store.record_update.return_value=True
    desk.archive=lambda:archive
    message={"chat":{"type":"private","id":456},"from":{"id":456,"is_bot":False},"reply_to_message":{"message_id":10}}
    assert desk.handle_finish_order(1,message,456,456,"Джек, порядок вылета: Nick 1 | Nick 3")
    assert not pending(desk.db,8)
    desk.db.execute("UPDATE outgoing SET event_key='jc:doc:8:1:456'")
    assert desk.handle_finish_order(2,message,456,456,"Джек, порядок вылета: Nick 1 | Nick 3")
    assert pending(desk.db,8)
    assert desk.get(8)[1]=="calculating"
    request=desk.get(8)[2]["finish_recalc"]
    assert request["revision"]==1 and request["artifact"]==p["artifact"]
    assert request["prior_state"]=="verified"
    assert desk.db.execute("SELECT kind FROM jc_rating_work").fetchone()[0]=="prepare"


def test_verified_correction_computes_preview_without_apply_and_retains_prior_receipt(saved,tmp_path):
    from ops_agent.jackclub.engine import import_rows
    from ops_agent.jackclub.finish_order import verify_previous_receipt
    _,_,old,events,users=saved
    for i,user in enumerate(users,1):
        user["id"]=i
    by_card={user["phone"]:user["id"] for user in users}
    old_rows=[{"user_id":by_card[player.card],"points":player.rating,"knockouts":player.kills} for player in old.players]
    old_preview={"preview_hash":"old-preview","rows":old_rows}
    archive=Archive(tmp_path/"published")
    report={"items":[{"source_id":e.source_id,"order":e.order,"close_time":END.isoformat()} for e in events]}
    artifact,fh=archive.save(old,report,events,CARDS,old_preview,[],[])
    wire={"rows":list(import_rows(old)),"file_hash":fh,"calculation_hash":artifact,
          "preview_hash":"old-preview","idempotency_key":"old-key"}
    receipt={"staging":False,"tournament_id":131,"revision":"old-key","rows":len(old_rows)}
    raw=digest([asdict(e) for e in events])
    p={"tid":131,"title":"Synthetic","description":"Synthetic","artifact":artifact,"file_hash":fh,
       "source_events_hash":raw,"raw_events_hash":raw,"revision":1,"tables":2,"bank_base":5000,"prize_places":10,
       "mechanics":{"knockout_mode":"bounty","bounty_multiplier":1,"rating_multiplier":"1"},
       "source_rule_hash":digest({"title":"Synthetic","description":"Synthetic"}),
       "start":START.isoformat(),"end":END.isoformat(),"preview_mode":"live",
       "preview":old_preview,"write_wire":wire,"write_receipt":receipt}
    verify_previous_receipt(archive,p)
    with pytest.raises(ValueError):
        verify_previous_receipt(archive,dict(p,write_receipt=dict(receipt,revision="wrong")))
    p["finish_recalc"]={"moved":"Nick 1","anchor":"Nick 3","prior_state":"verified","artifact":artifact,
                        "file_hash":fh,"revision":1,"raw_hash":raw}
    read=Mock()
    read.get.return_value={"item":{"title":"Synthetic","general_rules":"Synthetic","features":[]}}
    read.pages.side_effect=lambda path:users if path=="/users/" else [dict(x,rankings_calculated=True) for x in old_rows]
    writer=Mock()
    old_by_id={x["user_id"]:x for x in old_rows}
    def preview(path,request):
        assert path=="/tournaments/131/rating/preview/"
        rows=[{"user_id":by_card[x["Phone"][1:]],"points":x["ИГР Рейт"],"knockouts":x["ИГР Кил"],"place":place}
               for place,x in enumerate(request["rows"],1)]
        return {"preview_hash":"new-preview","rows":rows,
                "delta":[{"user_id":x["user_id"],"points_delta":x["points"]-old_by_id[x["user_id"]]["points"],"knockouts_delta":0} for x in rows],
                "prior_user_totals":[{"user_id":x["user_id"],"rating":10000,"knockouts":10,"rating_initial":0,"knockouts_initial":0} for x in rows]}
    writer.post.side_effect=preview
    desk=ClubDesk.__new__(ClubDesk)
    desk.archive=lambda:archive
    desk.reviewers={456,123}
    desk.db=sqlite3.connect(":memory:")
    with patch("ops_agent.jackclub.desk.clients",return_value=(read,None)), \
         patch("ops_agent.jackclub.desk.source",return_value=(report,events)), \
         patch("ops_agent.jackclub.desk.roster",return_value=CARDS), \
         patch("ops_agent.jackclub.desk.rating_writer",return_value=writer), \
         patch("ops_agent.jackclub.desk.source_integrity_issues",return_value=[]):
        new_p,result=desk.compute_rating(8,p,456,2)
    assert new_p["revision"]==2 and new_p["artifact"]!=artifact
    assert new_p["preview"]["preview_hash"]=="new-preview"
    assert new_p["publication_history"][-1]["write_receipt"]==receipt
    assert new_p["correction_baseline"]==old_rows
    assert not new_p.get("write_wire") and not new_p.get("write_receipt") and not new_p.get("finish_recalc")
    assert result.bank==old.bank and [x.card for x in result.players]==[CARDS[3],CARDS[0],CARDS[2],CARDS[1]]
    assert writer.post.call_count==1
    assert archive.load(artifact)[0].fingerprint()==artifact


def test_natural_rating_and_finish_directions_are_not_interchangeable():
    from ops_agent.jackclub.finish_order import parse_intent,looks_like_order
    assert parse_intent("Надо поменять местами в расчете рейтинга Игрок А поставить после Игрока Б")==(
        None,"Игрок А","Игрока Б","rank_swap")
    assert parse_intent("В расчёте рейтинга Игрок А должен стоять сразу после Игрока Б.")==(
        None,"Игрок А","Игрока Б","rank_after")
    assert parse_intent("Джек, Игрок А должен быть после Игрока Б")==(
        None,"Игрок А","Игрока Б","ambiguous")
    assert parse_intent("Джек, Игрок А вылетел сразу после Игрока Б.")==(
        None,"Игрок А","Игрока Б","finish_after")
    assert parse_intent("/jc_rank_order 131 Nick 1 | Nick 3")==(
        131,"Nick 1","Nick 3","rank_after")
    assert parse_intent("Если Игрок А должен быть после Игрока Б") is None
    assert not looks_like_order("Почему Игрок А стоит после Игрока Б?")
    assert not looks_like_order("Посчитай рейтинг за вчера")


def test_rank_after_moves_first_player_not_anchor_and_swap_requires_adjacency(saved):
    archive,p,old,_,users=saved
    _,new,_=propose(archive,p,users,"Nick 4","Nick 2",456,mode="rank_after")
    assert [x.card for x in new.players]==[CARDS[2],CARDS[1],CARDS[3],CARDS[0]]
    assert new.bank==old.bank
    _,swapped,_=propose(archive,p,users,"Nick 4","Nick 3",456,mode="rank_swap")
    assert [x.card for x in swapped.players]==[CARDS[2],CARDS[3],CARDS[1],CARDS[0]]
    with pytest.raises(ValueError):
        propose(archive,p,users,"Nick 4","Nick 2",456,mode="rank_swap")


def test_unique_russian_genitive_full_nickname_only(saved):
    from ops_agent.jackclub.finish_order import resolve_player
    _,_,old,_,users=saved
    users[1]["nickname"]="Максим TEST"
    assert resolve_player(old,users,"Максима test",inflection=True)==CARDS[1]
    with pytest.raises(ValueError):
        resolve_player(old,users,"Максима test")
    with pytest.raises(ValueError):
        resolve_player(old,users,"Максима",inflection=True)
    users[2]["nickname"]="Максима TEST"
    with pytest.raises(ValueError):
        resolve_player(old,users,"Максима test",inflection=True)


def test_natural_order_binds_only_unique_current_delivered_report(saved,monkeypatch):
    from ops_agent.jackclub.finish_order import recent_order_report
    archive,p,_,_,_=saved
    monkeypatch.setenv("HJOPS_RATING_WORKER_ENABLED","true")
    monkeypatch.setenv("HJOPS_OWNER_CONTROL_ENABLED","true")
    p.update(revision=1,title="Synthetic",tables=2,raw_events_hash="raw",write_wire={"key":"old"})
    desk=ClubDesk.__new__(ClubDesk)
    desk.s=SimpleNamespace(owner_user_id=456,sending_enabled=True)
    desk.artem=123
    desk.staff=-100
    desk.reviewers={123,456}
    desk.cfg=True
    desk.db=sqlite3.connect(":memory:")
    desk.db.row_factory=sqlite3.Row
    desk.db.execute("CREATE TABLE jc_jobs(id INTEGER,kind TEXT,state TEXT,payload TEXT)")
    desk.db.execute("CREATE TABLE jc_documents(outgoing_id INTEGER,target INTEGER,artifact TEXT,file_hash TEXT)")
    desk.db.execute("CREATE TABLE outgoing(id INTEGER,target_chat_id INTEGER,sent_message_id INTEGER,sent_at TEXT,event_key TEXT)")
    ensure_schema(desk.db)
    desk.db.execute("INSERT INTO jc_jobs VALUES(8,'rating','verified',?)",(json.dumps(p),))
    desk.db.execute("INSERT INTO jc_documents VALUES(1,456,?,?)",(p["artifact"],p["file_hash"]))
    desk.db.execute("INSERT INTO outgoing VALUES(1,456,10,datetime('now'),'jc:doc:8:1:456')")
    assert recent_order_report(desk.db,456)[0]["id"]==8
    desk.db.execute("INSERT INTO jc_jobs VALUES(9,'rating','verified',?)",(json.dumps(dict(p,tid=132)),))
    desk.db.execute("INSERT INTO jc_documents VALUES(2,456,?,?)",(p["artifact"],p["file_hash"]))
    desk.db.execute("INSERT INTO outgoing VALUES(2,456,11,datetime('now'),'jc:doc:9:1:456')")
    assert recent_order_report(desk.db,456) is None
    desk.db.execute("UPDATE outgoing SET sent_at=datetime('now','-2 days') WHERE id=2")
    desk.queue=Mock()
    desk.audit=Mock()
    desk.store=Mock()
    desk.store.record_update.return_value=True
    desk.archive=lambda:archive
    message={"chat":{"type":"private","id":456},"from":{"id":456,"is_bot":False}}
    assert desk.handle_finish_order(3,message,456,456,"Nick 1 должен быть после Nick 3")
    assert not pending(desk.db,8)
    assert "позже" in desk.queue.call_args.args[2]
    assert desk.handle_finish_order(4,message,456,456,"В расчете рейтинга Nick 1 должен быть после Nick 3")
    assert pending(desk.db,8)
    request=desk.get(8)[2]["finish_recalc"]
    assert request["mode"]=="rank_after" and request["natural"] is True
    assert request["artifact"]==p["artifact"] and request["revision"]==1


def test_typos_produce_private_choices_but_never_executable_patch(saved):
    from ops_agent.jackclub.finish_order import identity_choices,FinishOrderError
    archive,p,old,_,users=saved
    for i,user in enumerate(users,1):
        user["id"]=i
    users[3]["nickname"]="Артем"
    users[2]["nickname"]="Максим TEST"
    with pytest.raises(FinishOrderError) as err:
        propose(archive,p,users,"Артемм","Максима test",456,mode="rank_swap",natural=True)
    message=str(err.value)
    assert "/jc_rank_swap 131 id:4 | id:3" in message
    assert "Артем" in message and "Максим TEST" in message
    assert all(identity not in message for identity in CARDS)
    assert archive.load(p["artifact"])[0].fingerprint()==old.fingerprint()
    _,new,_=propose(archive,p,users,"id:4","id:3",456,mode="rank_swap")
    assert [x.card for x in new.players]==[CARDS[2],CARDS[3],CARDS[1],CARDS[0]]
    assert identity_choices(old,users,"id:4","id:3","rank_after")== (CARDS[3],CARDS[2])


def test_nonadjacent_typo_suggestion_requires_explicit_move(saved):
    from ops_agent.jackclub.finish_order import FinishOrderError
    archive,p,old,_,users=saved
    for i,user in enumerate(users,1):
        user["id"]=i
    users[3]["nickname"]="Артем"
    users[1]["nickname"]="Максим TEST"
    with pytest.raises(FinishOrderError) as err:
        propose(archive,p,users,"Артемм","Максима test",456,mode="rank_swap",natural=True)
    assert "не соседние" in str(err.value)
    assert "/jc_rank_order 131 id:4 | id:2" in str(err.value)


def test_explicit_tournament_natural_instruction():
    from ops_agent.jackclub.finish_order import parse_intent
    assert parse_intent("Джек, в итоговом рейтинге турнира №131 Игрок А должен стоять сразу после Игрока Б. Исправь порядок мест и пересчитай рейтинг.")==(
        131,"Игрок А","Игрока Б","rank_after")


def test_candidate_confirmation_requires_actual_private_owner_receipt(saved,monkeypatch):
    from ops_agent.jackclub.order_confirmation import offer,handle
    from ops_agent.jackclub.finish_order import FinishOrderError
    archive,p,old,_,users=saved
    monkeypatch.setenv("HJOPS_RATING_WORKER_ENABLED","true")
    monkeypatch.setenv("HJOPS_OWNER_CONTROL_ENABLED","true")
    p.update(revision=1,title="Synthetic",tables=2,raw_events_hash="raw",write_wire={"key":"old"})
    for i,user in enumerate(users,1):
        user["id"]=i
    users[3]["nickname"]="Артем"
    users[1]["nickname"]="Максим TEST"
    with pytest.raises(FinishOrderError) as err:
        propose(archive,p,users,"Артемм","Максима test",456,mode="rank_swap",natural=True)
    choice=err.value.choice
    assert choice and choice["mode"]=="rank_after"
    assert "Артем: 1 → 3" in choice["description"]
    desk=ClubDesk.__new__(ClubDesk)
    desk.s=SimpleNamespace(owner_user_id=456,sending_enabled=True)
    desk.artem=123
    desk.staff=-100
    desk.reviewers={123,456}
    desk.cfg=True
    desk.db=sqlite3.connect(":memory:")
    desk.db.row_factory=sqlite3.Row
    desk.db.execute("CREATE TABLE jc_jobs(id INTEGER,kind TEXT,state TEXT,payload TEXT)")
    desk.db.execute("CREATE TABLE jc_documents(outgoing_id INTEGER,target INTEGER,artifact TEXT,file_hash TEXT)")
    desk.db.execute("CREATE TABLE outgoing(id INTEGER PRIMARY KEY,target_chat_id INTEGER,sent_message_id INTEGER,sent_at TEXT,event_key TEXT,reply_markup_json TEXT)")
    ensure_schema(desk.db)
    desk.db.execute("INSERT INTO jc_jobs VALUES(8,'rating','verified',?)",(json.dumps(p),))
    desk.audit=Mock()
    desk.store=Mock()
    desk.store.record_update.return_value=True
    def queue(key,target,text,buttons=(),reply=None):
        markup={"inline_keyboard":[[{"text":label,"callback_data":data}] for label,data in buttons]}
        return desk.db.execute("INSERT INTO outgoing(target_chat_id,event_key,reply_markup_json) VALUES(?,?,?)",(target,"jc:"+key,json.dumps(markup))).lastrowid
    desk.queue=queue
    pid=offer(desk,8,p,choice)
    assert pid and offer(desk,8,p,choice)==pid
    assert desk.get(8)[1]=="verified" and not pending(desk.db,8)
    cb={"data":f"jc:order-confirm:{pid}","from":{"id":456,"is_bot":False},"message":{"chat":{"type":"private","id":456},"message_id":10}}
    assert handle(desk,1,cb) and not pending(desk.db,8)
    desk.db.execute("UPDATE outgoing SET sent_message_id=10,sent_at=datetime('now')")
    assert handle(desk,2,dict(cb,**{"from":{"id":123,"is_bot":False}})) and not pending(desk.db,8)
    assert handle(desk,3,cb) and pending(desk.db,8)
    assert desk.get(8)[2]["finish_recalc"]["moved"]=="id:4"
    assert desk.db.execute("SELECT kind FROM jc_rating_work").fetchone()[0]=="prepare"
    assert handle(desk,4,cb)
    assert desk.db.execute("SELECT COUNT(*) FROM jc_rating_work").fetchone()[0]==1
