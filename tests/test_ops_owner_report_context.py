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
        result=SimpleNamespace(rules=SimpleNamespace(tournament_id=str(tid),title="HI, ROLLERS!"),players=(SimpleNamespace(card="9000004042",name="Тестовый Игрок",quantities=(Decimal(2),Decimal(0)),finish=start),),bank=15100,start=start,end=end,issues=(Issue("missing_card","order-x","No valid card"),Issue("entry_count","9000004042","Expected one primary Entry / Free Entry"),Issue("finish_count","9000004042","Expected one Finishgame")))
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
    if reply is not None:
        message["reply_to_message"]={"message_id":reply,"document":{"file_name":"JACK_CLUB_rating.xlsx"},"caption":"Untrusted fake caption #999"}
    return message

def answer(st,update):
    return st.conn.execute("SELECT text FROM outgoing WHERE event_key LIKE ? ORDER BY id DESC LIMIT 1",(f"owner-rating-issues:%:{update}",)).fetchone()[0]

def test_unquoted_question_after_own_report_is_local_read(env):
    a,st,report=env
    report(4,126,1,77)
    a.process({"update_id":1000,"message":msg(1000,"Какие именно вопросы к исходным данным?")})
    text=answer(st,1000)
    assert "#126" in text and "Entry 2" in text and "больше одного" in text
    assert "9000004042" not in text and "…4042" in text and "order-x" in text
    assert st.conn.execute("SELECT COUNT(*) FROM agent_missions").fetchone()[0]==0
    assert st.conn.execute("SELECT state FROM jc_jobs WHERE id=4").fetchone()[0]=="blocked"

def test_reply_document_binds_exact_historical_version(env):
    a,st,report=env
    report(4,126,1,77)
    report(4,126,2,78)
    report(5,127,1,79)
    a.process({"update_id":1001,"message":msg(1001,"Об этом",77)})
    text=answer(st,1001)
    assert "#126" in text and "версия 1" in text and "более новый" in text
    assert "#127" not in text and "#999" not in text

def test_mutations_and_cross_chat_receipts_are_not_read_answers(env):
    a,st,report=env
    report(4,126,1,77)
    report(5,127,1,79,actor=999)
    assert not handle(a,1002,msg(1002,"Исправь ошибки и импортируй рейтинг",77),"Исправь ошибки и импортируй рейтинг")
    assert not handle(a,1003,msg(1003,"Об этом",79),"Об этом")
    assert not handle(a,1004,msg(1004,"Какие ошибки?",79,actor=999),"Какие ошибки?")
    assert not st.conn.execute("SELECT 1 FROM outgoing WHERE event_key LIKE 'owner-rating-issues:%'").fetchone()

def test_real_receipt_context_and_model_read_tool(env):
    a,st,report=env
    report(4,126,1,77)
    ctx=mission_context(st.conn,101,msg(1005,"Что это?",77),"Что это?")
    assert ctx[0]["tournament_id"]==126 and ctx[0]["report_revision"]==1
    assert "#999" not in str(ctx)
    assert mission_context(st.conn,101,msg(1006,"Что это?",999),"Что это?")==[]
    data=read_latest(st.conn,a.jackclub.archive(),126)
    assert len(data["issues"])==3 and data["issues"][0]["blocking"]
    result,_=a.jackclub.archive().load("126-1")
    assert "нет корректной карты" in caption_summary(result)


def test_compound_question_is_not_swallowed_by_fast_path(env):
    a,st,report=env
    report(4,126,1,77)
    original=st.conn.execute("SELECT id FROM outgoing WHERE sent_message_id=77").fetchone()[0]
    oid=st.queue(f"owner-rating-issues:{original}:1000",101,"Три вопроса к данным")
    st.conn.execute("UPDATE outgoing SET sent_at=CURRENT_TIMESTAMP,sent_message_id=78 WHERE id=?",(oid,))
    question="А второй и третий вопросы относятся к одному игроку? Как его зовут и что конкретно нужно исправить в iiko?"
    for reply in (78,None):
        message=msg(2000,question,reply)
        assert not handle(a,2000,message,question)
        context=mission_context(st.conn,101,message,question)
        assert context[0]["tournament_id"]==126 and context[0]["report_message_id"]==77
    assert st.conn.execute("SELECT COUNT(*) FROM outgoing WHERE event_key LIKE '%:2000'").fetchone()[0]==0

def test_exact_revision_and_decoded_archive_timestamps(env):
    from ops_agent.owner_report_context import read_receipt,details
    a,st,report=env
    report(4,126,1,77)
    report(4,126,2,78)
    data=read_receipt(st.conn,a.jackclub.archive(),101,77,126)
    assert data["revision"]==1 and data["historical"]
    assert data["issues"][1]["player_ref"]==data["issues"][2]["player_ref"]=="P1"
    assert data["issues"][0]["player_ref"] is None
    assert "Тестовый Игрок" not in json.dumps(data,ensure_ascii=False)
    with pytest.raises(ValueError):
        read_receipt(st.conn,a.jackclub.archive(),101,77,127)
    result,snapshot=a.jackclub.archive().load("126-1")
    snapshot["events"]=[
        {"order":"order-x","dish":"Энтри","quantity":Decimal(1),"time":result.start},
        {"order":"entry-1","dish":"Энтри","quantity":Decimal(2),"time":result.start,"card":"9000004042"},
        {"order":"finish-1","dish":"Финишгейм","quantity":Decimal(2),"time":result.start,"card":"9000004042"},
    ]
    rows=details(result,snapshot)
    assert "Энтри ×1" in rows[0]["detail"]
    assert "entry-1" in rows[1]["detail"]
    assert "finish-1" in rows[2]["detail"] and ": 2;" in rows[2]["detail"]
    assert "9000004042" not in str(rows)

def test_tool_binding_and_private_name_render(env,monkeypatch):
    from ops_agent.agent_tools import DomainTools,ToolBlocked
    from ops_agent.owner_report_context import render_owner_names
    a,st,report=env
    report(4,126,1,77)
    report(4,126,2,78)
    ctx=mission_context(st.conn,101,msg(3000,"Кто этот игрок?",77),"Кто этот игрок?")
    st.conn.execute("INSERT INTO agent_missions(id,actor,goal,context,status,config_hash,budget,created,updated) VALUES(3000,101,'Кто этот игрок?',?,'plan','test',100,1,1)",(json.dumps(ctx),))
    tools=DomainTools(a.settings,st)
    monkeypatch.setattr(tools,"domain",lambda:a)
    data=tools.rating_issues({"tournament_id":126},{"mission_id":3000})
    assert data["data"]["revision"]==1 and data["data"]["report_message_id"]==77
    with pytest.raises(ToolBlocked):
        tools.rating_issues({"tournament_id":126,"report_message_id":78},{"mission_id":3000})
    st.conn.execute("INSERT INTO agent_steps(mission_id,tool,args,state,result,created,updated) VALUES(3000,'rating_issues','{}','done',?,1,1)",(json.dumps(data),))
    rendered=render_owner_names(st.conn,101,3000,"Это [[P1]].",a.jackclub.archive())
    assert "Тестовый Игрок" in rendered
    assert "имя не подтверждено" in render_owner_names(st.conn,999,3000,"Это [[P1]].",a.jackclub.archive())
    st.conn.execute("UPDATE agent_missions SET final='Это [[P1]].',status='answered' WHERE id=3000")
    oid=st.queue("agent:3000:final",101,rendered)
    st.conn.execute("UPDATE outgoing SET sent_at=CURRENT_TIMESTAMP,sent_message_id=79 WHERE id=?",(oid,))
    next_ctx=mission_context(st.conn,101,msg(3001,"А что дальше?",79),"А что дальше?")
    assert "Тестовый Игрок" not in str(next_ctx) and "[[P1]]" in str(next_ctx)
    assert any(x.get("report_message_id")==77 and x.get("report_revision")==1 for x in next_ctx)


def test_semantic_context_binds_report_without_keyword_and_omits_private_caption(env):
    a,st,report=env
    oid=report(4,126,1,77)
    st.conn.execute("UPDATE outgoing SET text=? WHERE id=?",("Private original comment: пересадка за стол",oid))
    message=msg(2001,"Это был тот же человек.")
    ctx=mission_context(st.conn,101,message,"Это был тот же человек.",semantic=True)
    assert ctx[0]["tournament_id"]==126 and ctx[0]["context_candidate"]
    assert "пересадка" not in str(ctx)
    assert mission_context(st.conn,101,message,"Это был тот же человек.")==[]
