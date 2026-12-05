import os
import json
from datetime import datetime,timedelta
from unittest.mock import patch,Mock
from types import SimpleNamespace
from ops_agent.core import Settings,Store,OperationsAgent
from ops_agent import owner_capabilities as cap
from ops_agent.jackclub.engine import MSK

ENV={"HJOPS_OWNER_CONTROL_ENABLED":"true","HJOPS_JACKCLUB_ENABLED":"true",
     "HJOPS_JACKCLUB_EXPRESS_CHAT_ID":"-200","HJOPS_JACKCLUB_STAFF_CHAT_ID":"-100",
     "HJOPS_JACKCLUB_ARTEM_ID":"123","HJOPS_JACKCLUB_SCHEDULE_APPROVERS":"456,789"}
def agent(tmp_path):
    s=Settings(owner_user_id=456,operations_chat_ids=frozenset({-100}),
        strategy_chat_ids=frozenset({-200}),dialogue_chat_ids=frozenset({-200}),
        multichat_enabled=True,sending_enabled=True,database_path=tmp_path/"ops.sqlite")
    st=Store(s.database_path)
    return OperationsAgent(s,st),st

def msg(a,n,text,actor=456,chat=456,kind="private",**kw):
    a.process({"update_id":n,"message":{"message_id":n,"chat":{"type":kind,"id":chat},
               "from":{"id":actor},"text":text,**kw}})

def test_catalog_and_canonical_route(tmp_path):
    with patch.dict(os.environ,ENV):
        a,st=agent(tmp_path)
        msg(a,1,"/capabilities")
        assert "OWNER CONTROL" in st.conn.execute("SELECT text FROM outgoing").fetchone()[0]
        msg(a,2,"/owner /health")
        assert "локальная диагностика" in st.conn.execute("SELECT text FROM outgoing ORDER BY id DESC").fetchone()[0]
        msg(a,3,"Джек, покажи остатки")
        assert "iiko" in st.conn.execute("SELECT text FROM outgoing ORDER BY id DESC").fetchone()[0]
        msg(a,4,"/owner /not_registered")
        assert "Ничего не выполнено" in st.conn.execute("SELECT text FROM outgoing ORDER BY id DESC").fetchone()[0]
        assert cap.resolve("Джек, покажи рейтинг за 2026-12")=="/jc_rating_month 2026-12"
        assert cap.resolve("не создавай турнир") is None
        assert cap.resolve("Джек, создай на 29 декабря HONOR & MORE").startswith("/owner_intent ")
        assert cap.resolve("Джек, создай на рабочем столе файл") is None

def test_private_schedule_scope_and_approval(tmp_path):
    with patch.dict(os.environ,ENV):
        a,st=agent(tmp_path)
        group=a.jackclub.create("schedule","approval",{"schedule_target":-200},789)
        day=datetime.now(MSK).date()+timedelta(days=5)
        draft={"status":"draft","source_id":42,"started_at":day.isoformat()+"T19:10:00+03:00","fields":{"title":"HONOR & MORE"}}
        with patch("ops_agent.jackclub.desk.clients",return_value=(Mock(),None)),patch("ops_agent.jackclub.desk.history",return_value=[]),patch("ops_agent.jackclub.desk.prepare",return_value=[draft]):
            msg(a,10,f"/jc_schedule {day.isoformat()} — HONOR & MORE")
            rows=st.conn.execute("SELECT id,state,payload FROM jc_jobs ORDER BY id").fetchall()
            assert rows[0][1]=="approval"
            i=rows[1][0]
            assert rows[1][1]=="approval"
            assert json.loads(rows[1][2])["schedule_target"]==456
            out=st.conn.execute("SELECT * FROM outgoing WHERE event_key=?",(f"jc:schedule-review:{i}",)).fetchone()
            assert out["target_chat_id"]==456
            st.sent(out["id"],90)
            def click(n,actor,chat,kind):
                a.process({"update_id":n,"callback_query":{"data":f"jc:publish:{i}","from":{"id":actor},"message":{"chat":{"id":chat,"type":kind},"message_id":90}}})
            click(11,789,456,"private")
            click(12,456,-200,"supergroup")
            assert a.jackclub.get(i)[1]=="approval"
            click(13,456,456,"private")
            assert a.jackclub.get(i)[1]=="approved_read_only"
            assert a.jackclub.get(group)[1]=="approval"
            assert not st.conn.execute("SELECT 1 FROM outgoing WHERE target_chat_id<0").fetchone()
            click(14,456,456,"private")
            assert a.jackclub.get(i)[1]=="approved_read_only"

def test_other_private_actor_cannot_prepare_schedule(tmp_path):
    with patch.dict(os.environ,ENV):
        a,st=agent(tmp_path)
        msg(a,20,"/jc_schedule 2026-12-29 — HONOR & MORE",actor=789,chat=789)
        assert not st.conn.execute("SELECT 1 FROM jc_jobs").fetchone()

def test_owner_private_source_does_not_replace_express(tmp_path):
    with patch.dict(os.environ,ENV):
        a,st=agent(tmp_path)
        group=a.jackclub.create("schedule","source",{"permission_by":789},789)
        with patch.object(a.jackclub,"prepare_schedule") as prepare:
            msg(a,30,"Джек, расписание: 2026-12-29 — HONOR & MORE")
            assert prepare.call_count==1
            assert prepare.call_args.args[1]["schedule_target"]==456
            assert a.jackclub.get(group)[1]=="source"

def test_model_router_requires_exact_owner_confirmation(tmp_path):
    with patch.dict(os.environ,ENV):
        a,st=agent(tmp_path)
        # Enable only the mock planner; never call a real model.
        a.owner_intents.s=SimpleNamespace(owner_user_id=456,ai_enabled=True,sending_enabled=True)
        msg(a,40,"/owner покажи состояние Джека подробно")
        assert st.conn.execute("SELECT status FROM owner_intents WHERE id=40").fetchone()[0]=="pending"
        client=Mock()
        client.with_options.return_value.responses.create.return_value=SimpleNamespace(output_text=json.dumps({"command":"/health","args":"","uncertainty":""}))
        assert a.owner_intents.run_one(client,"fake")
        row=st.conn.execute("SELECT * FROM outgoing WHERE event_key='owner-intent-card:40'").fetchone()
        assert row["target_chat_id"]==456
        assert st.conn.execute("SELECT COUNT(*) FROM outgoing WHERE event_key='owner-response:40'").fetchone()[0]==0
        st.sent(row["id"],92)
        def click(n,actor,chat,mid):
            a.process({"update_id":n,"callback_query":{"data":"oc2:run:40","from":{"id":actor},"message":{"chat":{"type":"private","id":chat},"message_id":mid}}})
        click(41,789,789,92)
        click(42,456,456,999)
        assert st.conn.execute("SELECT status FROM owner_intents WHERE id=40").fetchone()[0]=="ready"
        # A changed stored command cannot be approved by a card showing another action.
        st.conn.execute("UPDATE owner_intents SET command='/digest' WHERE id=40")
        click(43,456,456,92)
        assert st.conn.execute("SELECT status FROM owner_intents WHERE id=40").fetchone()[0]=="ready"
        st.conn.execute("UPDATE owner_intents SET command='/health' WHERE id=40")
        click(45,456,456,92)
        assert st.conn.execute("SELECT status FROM owner_intents WHERE id=40").fetchone()[0]=="dispatched"
        assert "локальная диагностика" in st.conn.execute("SELECT text FROM outgoing WHERE event_key='owner-response:45'").fetchone()[0]
        click(44,456,456,92)
        assert not st.conn.execute("SELECT 1 FROM outgoing WHERE event_key='owner-response:44'").fetchone()

def test_model_cannot_propose_unregistered_or_emergency_command():
    from ops_agent.owner_intents import candidate
    assert candidate({"command":"/shell","args":"id","uncertainty":""}) is None
    assert candidate({"command":"/dev_resume","args":"","uncertainty":""}) is None
    assert candidate({"command":"/health","args":"/dev_resume","uncertainty":""}) is None
    assert candidate({"command":"/jc_schedule","args":"tomorrow test","uncertainty":""}) is None
    assert candidate({"command":"/jc_rating_month","args":"2026-12","uncertainty":"not sure"}) is None

def test_clarification_context_survives_restart_and_natural_confirmation(tmp_path):
    with patch.dict(os.environ,ENV):
        a,st=agent(tmp_path)
        a.owner_intents.s=SimpleNamespace(owner_user_id=456,ai_enabled=True,sending_enabled=True)
        msg(a,100,"Джек, создай турнир HONOR & MORE")
        client=Mock()
        client.with_options.return_value.responses.create.return_value=SimpleNamespace(output_text=json.dumps({"command":"none","args":"","uncertainty":"На какую дату?"}))
        assert a.owner_intents.run_one(client,"fake")
        out=st.conn.execute("SELECT * FROM outgoing WHERE event_key='owner-intent-question:100'").fetchone()
        st.sent(out["id"],1000)
        st.conn.commit()
        from ops_agent.owner_intents import OwnerIntents
        a.owner_intents=OwnerIntents(a.owner_intents.s,st)
        msg(a,101,"29 декабря")
        assert st.conn.execute("SELECT status FROM owner_intents WHERE id=100").fetchone()[0]=="superseded"
        client.with_options.return_value.responses.create.return_value=SimpleNamespace(output_text=json.dumps({"command":"/jc_schedule","args":"2026-12-29 — HONOR & MORE","uncertainty":""}))
        assert a.owner_intents.run_one(client,"fake")
        data=json.loads(client.with_options.return_value.responses.create.call_args.kwargs["input"])
        assert data["prior_turns"][0]["request"]=="создай турнир HONOR & MORE"
        assert data["request"]=="29 декабря"
        out=st.conn.execute("SELECT * FROM outgoing WHERE event_key='owner-intent-card:101'").fetchone()
        st.sent(out["id"],1001)
        with patch.object(a.jackclub,"prepare_schedule") as prepare:
            msg(a,102,"Да")
            assert prepare.call_count==1
            msg(a,102,"Да")
            assert prepare.call_count==1
        assert st.conn.execute("SELECT status FROM owner_intents WHERE id=101").fetchone()[0]=="dispatched"

def test_revision_invalidates_previous_card_and_does_not_execute(tmp_path):
    with patch.dict(os.environ,ENV):
        a,st=agent(tmp_path)
        a.owner_intents.s=SimpleNamespace(owner_user_id=456,ai_enabled=True,sending_enabled=True)
        msg(a,200,"/owner покажи состояние Джека подробно")
        client=Mock()
        client.with_options.return_value.responses.create.return_value=SimpleNamespace(output_text=json.dumps({"command":"/health","args":"","uncertainty":""}))
        assert a.owner_intents.run_one(client,"fake")
        out=st.conn.execute("SELECT * FROM outgoing WHERE event_key='owner-intent-card:200'").fetchone()
        st.sent(out["id"],2000)
        msg(a,201,"Нет, покажи общую сводку")
        assert st.conn.execute("SELECT status FROM owner_intents WHERE id=200").fetchone()[0]=="superseded"
        a.process({"update_id":202,"callback_query":{"data":"oc2:run:200","from":{"id":456},"message":{"chat":{"type":"private","id":456},"message_id":2000}}})
        assert not st.conn.execute("SELECT 1 FROM outgoing WHERE event_key='owner-response:202'").fetchone()
        client.with_options.return_value.responses.create.return_value=SimpleNamespace(output_text=json.dumps({"command":"/digest","args":"","uncertainty":""}))
        assert a.owner_intents.run_one(client,"fake")
        out=st.conn.execute("SELECT * FROM outgoing WHERE event_key='owner-intent-card:201'").fetchone()
        st.sent(out["id"],2001)
        msg(a,203,"Отмена")
        assert st.conn.execute("SELECT status FROM owner_intents WHERE id=201").fetchone()[0]=="cancelled"
