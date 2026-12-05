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
    result=calculate(rows,Rules("1","Synthetic","Synthetic","v2","test",2,123,"bounty"),START,END,[CARD])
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
