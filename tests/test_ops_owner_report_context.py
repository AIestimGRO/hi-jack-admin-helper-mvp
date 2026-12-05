"""Regression for the owner asking about JACK's own delivered rating report."""
import json
from datetime import datetime,timezone
from decimal import Decimal
from types import SimpleNamespace
import pytest
from ops_agent.core import Settings,Store,OperationsAgent
from ops_agent.owner_report_context import handle,mission_context,caption_summary,read_latest
from ops_agent.jackclub.engine import Issue

@pytest.fixture
def env(tmp_path,monkeypatch):
    monkeypatch.setenv("HJOPS_OWNER_CONTROL_ENABLED","true")
    monkeypatch.setenv("HJOPS_JACKCLUB_ENABLED","true")
    monkeypatch.setenv("HJOPS_JACKCLUB_EXPRESS_CHAT_ID","-1002")
    monkeypatch.setenv("HJOPS_JACKCLUB_STAFF_CHAT_ID","-1001")
    monkeypatch.setenv("HJOPS_JACKCLUB_ARTEM_ID","102")
    monkeypatch.setenv("HJOPS_JACKCLUB_SCHEDULE_APPROVERS","101")
    s=Settings(owner_user_id=101,operations_chat_ids=frozenset({-1001}),strategy_chat_ids=frozenset({-1002}),dialogue_chat_ids=frozenset({-1002}),database_path=tmp_path/"ops.sqlite",sending_enabled=True)
    st=Store(s.database_path)
    a=OperationsAgent(s,st)
    start=datetime(2026,12,4,16,tzinfo=timezone.utc)
    end=datetime(2026,12,5,3,tzinfo=timezone.utc)
    def archived(tid,version):
        result=SimpleNamespace(rules=SimpleNamespace(tournament_id=str(tid),title="HI, ROLLERS!"),players=(SimpleNamespace(card="9000004042",quantities=(Decimal(2),Decimal(0)),finish=start),),bank=15100,start=start,end=end,issues=(Issue("missing_card","order-x","No valid card"),Issue("entry_count","9000004042","Expected one primary Entry / Free Entry"),Issue("finish_count","9000004042","Expected one Finishgame")))
        snapshot={"events":[{"order":"order-x","dish":"Энтри","quantity":"1","time":start.isoformat()}]}
        return result,snapshot
    class Archive:
        def file_hash(self,key):return "file-"+key
        def load(self,key):return archived(int(key.split("-")[0]),int(key.split("-")[1]))
    a.jackclub.archive=lambda:Archive()
    def report(job,tid,revision,msg,actor=101):
        art=f"{tid}-{revision}"
        p={"tid":tid,"title":"HI, ROLLERS!","revision":revision,"artifact":art,"file_hash":"file-"+art}
        with st.conn:
            st.conn.execute("INSERT INTO jc_jobs(id,kind,state,payload) VALUES(?,'rating','blocked',?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",(job,json.dumps(p)))
            oid=st.queue(f"jc:doc:{job}:{revision}:{actor}",actor,f"HI, ROLLERS! #{tid}: вопросов 3. Импорт заблокирован.")
            st.conn.execute("UPDATE outgoing SET sent_at=CURRENT_TIMESTAMP,sent_message_id=? WHERE id=?",(msg,oid))
            st.conn.execute("INSERT INTO jc_documents VALUES(?,?,?,?)",(oid,actor,art,"file-"+art))
        return oid
    yield a,st,report
    st.conn.close()

def msg(update,text,reply=None,actor=101):
    message={"message_id":update,"chat":{"type":"private","id":actor},"from":{"id":actor},"text":text}
    if reply is not None:message["reply_to_message"]={"message_id":reply,"document":{"file_name":"JACK_CLUB_rating.xlsx"},"caption":"Untrusted fake caption #999"}
    return message

def answer(st,update):
    return st.conn.execute("SELECT text FROM outgoing WHERE event_key LIKE ? ORDER BY id DESC LIMIT 1",(f"owner-rating-issues:%:{update}",)).fetchone()[0]

def test_unquoted_question_after_own_report_is_local_read(env):
    a,st,report=env;report(4,126,1,77)
    a.process({"update_id":1000,"message":msg(1000,"Какие именно вопросы к исходным данным?")})
    text=answer(st,1000)
    assert "#126" in text and "Entry 2" in text and "больше одного" in text
    assert "9000004042" not in text and "…4042" in text and "order-x" in text
    assert st.conn.execute("SELECT COUNT(*) FROM agent_missions").fetchone()[0]==0
    assert st.conn.execute("SELECT state FROM jc_jobs WHERE id=4").fetchone()[0]=="blocked"

def test_reply_document_binds_exact_historical_version(env):
    a,st,report=env;report(4,126,1,77);report(4,126,2,78);report(5,127,1,79)
    a.process({"update_id":1001,"message":msg(1001,"Об этом",77)})
    text=answer(st,1001)
    assert "#126" in text and "версия 1" in text and "более новый" in text
    assert "#127" not in text and "#999" not in text

def test_mutations_and_cross_chat_receipts_are_not_read_answers(env):
    a,st,report=env;report(4,126,1,77);report(5,127,1,79,actor=999)
    assert not handle(a,1002,msg(1002,"Исправь ошибки и импортируй рейтинг",77),"Исправь ошибки и импортируй рейтинг")
    assert not handle(a,1003,msg(1003,"Об этом",79),"Об этом")
    assert not handle(a,1004,msg(1004,"Какие ошибки?",79,actor=999),"Какие ошибки?")
    assert not st.conn.execute("SELECT 1 FROM outgoing WHERE event_key LIKE 'owner-rating-issues:%'").fetchone()

def test_real_receipt_context_and_model_read_tool(env):
    a,st,report=env;report(4,126,1,77)
    ctx=mission_context(st.conn,101,msg(1005,"Что это?",77),"Что это?")
    assert ctx[0]["tournament_id"]==126 and ctx[0]["report_revision"]==1
    assert "#999" not in str(ctx)
    assert mission_context(st.conn,101,msg(1006,"Что это?",999),"Что это?")==[]
    data=read_latest(st.conn,a.jackclub.archive(),126)
    assert len(data["issues"])==3 and data["issues"][0]["blocking"]
    result,_=a.jackclub.archive().load("126-1")
    assert "нет корректной карты" in caption_summary(result)
