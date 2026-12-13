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
