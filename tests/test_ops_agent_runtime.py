"""JACK6 acceptance: real SQLite, real domain adapters, mocked remote transport."""
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock,patch
import pytest
from ops_agent import api_budget,agent_models
from ops_agent.core import OperationsAgent,Settings,Store
from ops_agent.agent_runtime import MissionDesk
from ops_agent.agent_tools import DomainTools,REGISTRY,ToolBlocked
from ops_agent.bot import deliver_pending,TelegramError
from ops_agent.resilience import connection

OWNER=456
STAFF=-100
EXPRESS=-200

class Model:
    def __init__(self):
        self.answers=[]
        self.calls=[]
        self.responses=self
    def with_options(self,**kwargs): return self
    def create(self,**kwargs):
        self.calls.append(kwargs)
        if not self.answers:
            raise AssertionError("Unexpected model call")
        answer=self.answers.pop(0)
        if isinstance(answer,Exception):
            raise answer
        return SimpleNamespace(output_text=json.dumps(answer,ensure_ascii=False),model=kwargs["model"],usage=SimpleNamespace(input_tokens=400,output_tokens=150))

class Telegram:
    def __init__(self):
        self.calls=[]
        self.number=800
        self.fail=False
    def call(self,method,payload):
        self.calls.append((method,payload))
        if self.fail and payload.get("chat_id")==STAFF:
            raise TelegramError("lost response")
        self.number+=1
        return {"message_id":self.number}
    def send_document(self,data,name,mime,chat_id,caption):
        return self.call("sendDocument",{"chat_id":chat_id,"data":data,"name":name,"mime":mime,"caption":caption})

@pytest.fixture
def env(tmp_path,monkeypatch):
    cfg={tier:{"model":"test-"+tier,"effort":"high" if tier=="deep" else "","max_output":1024}
         for tier in ("fast","standard","deep","engineering")}
    values={"HJOPS_AGENT_ENABLED":"true","HJOPS_AGENT_WRITE_ENABLED":"true","HJOPS_OWNER_CONTROL_ENABLED":"true","HJOPS_OWNER_CONTROL_CHAT_IDS":"-100,-200",
        "HJOPS_API_BUDGET_ENABLED":"true","HJOPS_API_DAILY_USD":"100","HJOPS_API_MONTHLY_USD":"1000",
        "HJOPS_AGENT_MISSION_USD":"5","HJOPS_AGENT_MODELS_JSON":json.dumps(cfg),
        "HJOPS_API_RATES_JSON":json.dumps({v["model"]:{"input_per_million":1,"output_per_million":2} for v in cfg.values()}),
        "HJOPS_FOUNDATION_DB":str(tmp_path/"foundation.sqlite"),"HJOPS_STAFF_COMPACT_ENABLED":"true",
        "HJOPS_JACKCLUB_ENABLED":"true","HJOPS_JACKCLUB_EXPRESS_CHAT_ID":str(EXPRESS),
        "HJOPS_JACKCLUB_STAFF_CHAT_ID":str(STAFF),"HJOPS_JACKCLUB_ARTEM_ID":"201",
        "HJOPS_JACKCLUB_SCHEDULE_APPROVERS":str(OWNER),"HJOPS_RATING_WORKER_ENABLED":"true"}
    for k,v in values.items():
        monkeypatch.setenv(k,v)
    for k in ("HJOPS_AGENT_AUTO_REASONING","HJOPS_AGENT_REVIEW_ENABLED","HJOPS_AGENT_LOCAL_WRITE_ENABLED","HJOPS_AGENT_DETERMINISTIC_ENABLED","HJOPS_AGENT_SCHEDULE_WRITE_ENABLED","HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED"):
        monkeypatch.setenv(k,"false")
    for k in ("HJOPS_IIKO_ENABLED","HJOPS_JACKSIDE_ENABLED","HJOPS_CIRCUIT_BREAKER_ENABLED","HJOPS_FOUNDATION_ENABLED"):
        monkeypatch.setenv(k,"false")
    s=Settings(owner_user_id=OWNER,operations_chat_ids=frozenset({STAFF}),strategy_chat_ids=frozenset({EXPRESS}),
        dialogue_chat_ids=frozenset({EXPRESS}),database_path=tmp_path/"ops.sqlite",
        multichat_enabled=True,management_enabled=True,task_suggestions_enabled=True,
        task_suggestion_chat_ids=frozenset({STAFF}),sending_enabled=True,ai_enabled=True)
    st=Store(s.database_path)
    a=OperationsAgent(s,st)
    model=Model()
    client=api_budget.wrap(model)
    tg=Telegram()
    msg(a,1,"/team_setup 201 202")
    deliver_pending(tg,s,st)
    yield SimpleNamespace(s=s,st=st,a=a,model=model,client=client,tg=tg,tools=DomainTools(s,st))
    st.conn.close()

def msg(a,n,text,actor=OWNER,chat=OWNER,**extra):
    a.process({"update_id":n,"message":{"message_id":n,"chat":{"type":"private" if chat==actor else "supergroup","id":chat},"from":{"id":actor},"text":text,**extra}})

def click(e,n,mission,action,actor=OWNER,mid=None,revision=None):
    m=e.a.missions.row(mission)
    if mid is None:
        mid=e.st.conn.execute("SELECT sent_message_id FROM outgoing WHERE id=?",(m["prompt_id"],)).fetchone()[0]
    e.a.process({"update_id":n,"callback_query":{"data":f"ag6:{action}:{mission}:{revision or m['revision']}","from":{"id":actor},"message":{"chat":{"type":"private","id":OWNER},"message_id":mid}}})

def action(tool=None,args=None,*,kind="tool",message="",evidence=(),tier="none"):
    return {"action":kind,"tool":tool or "none","arguments":json.dumps(args or {}),"message":message,"evidence":list(evidence),"tier":tier}

def step(e,answer=None):
    if answer is not None:
        e.model.answers.append(answer)
    assert e.a.missions.run_one(e.client,e.tools)

def route(e,tier="standard"):
    step(e,{"tier":tier,"reason":"Проверка сложности"})

def last_step(e,mission):
    return e.st.conn.execute("SELECT * FROM agent_steps WHERE mission_id=? ORDER BY id DESC",(mission,)).fetchone()

def status(e,i):return e.a.missions.row(i)["status"]
def drain(e):
    for _ in range(5):
        if not deliver_pending(e.tg,e.s,e.st):
            break

def test_novel_goal_composes_tools_observes_and_replans(env):
    e=env
    msg(e.a,10,"Разберись, почему работа клуба стоит, проверь задачи и состояние служб")
    route(e,"deep")
    assert status(e,10)=="wait_model"
    drain(e)
    click(e,11,10,"deep",actor=999)
    assert status(e,10)=="wait_model"
    msg(e.a,12,"Давай глубокий")
    assert status(e,10)=="plan"
    step(e,action("health"))
    step(e)
    assert last_step(e,10)["state"]=="done"
    first=last_step(e,10)["id"]
    step(e,action("tasks"))
    assert json.loads(e.model.calls[-1]["input"])["prior_steps"][0]["tool"]=="health"
    assert e.model.calls[-1]["model"]=="test-deep"
    assert e.model.calls[-1]["reasoning"]=={"effort":"high"}
    step(e)
    second=last_step(e,10)["id"]
    # Model sees no tasks, chooses another actual tool rather than invent a cause.
    step(e,action("staff"))
    step(e)
    third=last_step(e,10)["id"]
    assert last_step(e,10)["state"]=="done"
    step(e,action(kind="finish",message="Задачи и состояние проверены. Причина остановки не доказана.",evidence=[first,second,third]))
    assert status(e,10)=="answered"
    with connection() as db:
        assert db.execute("SELECT COUNT(*) FROM api_mission_usage WHERE mission='jack6:456:10'").fetchone()[0]==5
    assert e.st.conn.execute("SELECT COUNT(*) FROM agent_calls WHERE mission_id=10 AND state='done'").fetchone()[0]==5

def test_clarify_restart_then_confirm_real_task(env):
    e=env
    msg(e.a,20,"Поручи сотруднику сверить склад")
    route(e)
    step(e,action(kind="ask",message="Кому поручить?"))
    drain(e)
    # Restart desk with the same database.
    e.a.missions=MissionDesk(e.s,e.st)
    msg(e.a,21,"Артёму")
    assert status(e,20)=="plan"
    step(e,action("task_create",{"assignee":"Артём","summary":"Сверить склад"}))
    assert json.loads(e.model.calls[-1]["input"])["clarifications"][0]["owner_answer"]=="Артёму"
    assert status(e,20)=="wait_approval"
    assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==0
    drain(e)
    click(e,22,20,"run",actor=999)
    assert status(e,20)=="wait_approval"
    msg(e.a,23,"Да")
    assert status(e,20)=="execute"
    step(e)
    row=last_step(e,20)
    assert row["state"]=="done"
    data=json.loads(row["result"])["data"]
    task=e.st.get_item(data["task_id"])
    assert task["summary"]=="Сверить склад"
    msg(e.a,23,"Да")
    assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==1
    step(e,action(kind="finish",message="Поручение зарегистрировано.",evidence=[row["id"]]))
    assert status(e,20)=="verified"

def test_changed_args_after_approval_cannot_execute(env):
    e=env
    msg(e.a,30,"Попроси проверить склад")
    route(e)
    step(e,action("task_create",{"assignee":"Артём","summary":"Проверить склад"}))
    drain(e)
    click(e,31,30,"run")
    e.st.conn.execute("UPDATE agent_steps SET args=? WHERE mission_id=30",(json.dumps({"assignee":"Илья","summary":"Другое"}),))
    e.st.conn.commit()
    step(e)
    assert status(e,30)=="blocked"
    assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==0

def test_revised_card_rejects_stale_click(env):
    e=env
    msg(e.a,40,"Попроси проверить склад")
    route(e)
    step(e,action("task_create",{"assignee":"Артём","summary":"Склад"}))
    drain(e)
    m=e.a.missions.row(40)
    old=m["revision"]
    mid=e.st.conn.execute("SELECT sent_message_id FROM outgoing WHERE id=?",(m["prompt_id"],)).fetchone()[0]
    msg(e.a,41,"Нет, только холодильник")
    assert status(e,40)=="plan"
    click(e,42,40,"run",mid=mid,revision=old)
    assert status(e,40)=="plan"
    step(e,action("task_create",{"assignee":"Артём","summary":"Холодильник"}))
    drain(e)
    click(e,43,40,"run")
    step(e)
    assert e.st.conn.execute("SELECT summary FROM work_items").fetchone()[0]=="Холодильник"

@pytest.mark.parametrize("fail",[False,True])
def test_chat_write_requires_delivery_receipt_and_never_retries(env,fail):
    e=env
    msg(e.a,50,"Отправь в STAFF сообщение")
    route(e)
    step(e,action("send_chat",{"chat":str(STAFF),"text":"Проверьте склад"}))
    drain(e)
    assert not any(x[1]["chat_id"]==STAFF for x in e.tg.calls)
    click(e,51,50,"run")
    step(e)
    assert status(e,50)=="waiting_delivery"
    e.tg.fail=fail
    drain(e)
    drain(e)
    sends=[x for x in e.tg.calls if x[1]["chat_id"]==STAFF]
    assert len(sends)==1
    e.a.missions.reconcile()
    if fail:
        assert status(e,50)=="uncertain"
        assert last_step(e,50)["state"]=="uncertain"
    else:
        assert status(e,50)=="plan"
        assert json.loads(last_step(e,50)["result"])["data"]["message_id"]>0

def test_crash_recovery_does_not_repeat_write(env):
    e=env
    msg(e.a,60,"Поставь поручение")
    route(e)
    step(e,action("task_create",{"assignee":"Артём","summary":"Склад"}))
    drain(e)
    click(e,61,60,"run")
    e.st.conn.execute("UPDATE agent_missions SET status='executing' WHERE id=60")
    e.st.conn.execute("UPDATE agent_steps SET state='running' WHERE mission_id=60")
    e.st.conn.commit()
    desk=MissionDesk(e.s,e.st)
    desk.recover()
    assert desk.row(60)["status"]=="uncertain"
    assert not desk.run_one(e.client,e.tools)
    assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==0

def test_wrong_owner_and_unregistered_tools(env):
    e=env
    msg(e.a,70,"создай поручение",actor=999,chat=999)
    assert e.a.missions.row(70) is None
    msg(e.a,71,"Новая задача")
    route(e)
    step(e,action("shell",{"cmd":"id"}))
    assert status(e,71)=="blocked"
    with pytest.raises(ToolBlocked):
        REGISTRY["rating_start"].validate({"tournament_id":True})
    with pytest.raises(ToolBlocked):
        REGISTRY["send_chat"].validate({"chat":"-100","text":"ok","arbitrary":1})

def test_budget_blocks_before_model_and_preserves_ledger(env,monkeypatch):
    e=env
    monkeypatch.setenv("HJOPS_AGENT_MISSION_USD","0.000001")
    msg(e.a,80,"Покажи состояние")
    route(e)
    assert status(e,80)=="blocked"
    assert not e.model.calls
    with connection() as db:
        assert db.execute("SELECT COUNT(*) FROM api_usage").fetchone()[0]==0

def test_missing_model_never_silently_substituted(env):
    e=env
    msg(e.a,90,"Сложная аналитика")
    route(e,"reasoning")
    assert status(e,90)=="wait_model"
    drain(e)
    click(e,91,90,"reasoning")
    assert status(e,90)=="wait_model"
    assert len(e.model.calls)==1

def test_provider_failure_no_hidden_downgrade(env):
    e=env
    msg(e.a,95,"Сложная аналитика")
    route(e,"deep")
    drain(e)
    click(e,96,95,"deep")
    step(e,TimeoutError())
    assert status(e,95)=="blocked"
    assert e.model.calls[-1]["model"]=="test-deep"
    with connection() as db:
        assert db.execute("SELECT COUNT(*) FROM api_usage WHERE status='reserved'").fetchone()[0]==1

def test_rating_recheck_native_queue_and_verification_revision(env):
    e=env
    d=e.a.jackclub
    p={"tid":125,"revision":3,"title":"Test","start":"2026-12-01T16:00:00+03:00","end":"2026-12-02T04:00:00+03:00"}
    with e.st.conn:
        i=d.create("rating","verified",p,OWNER)
    msg(e.a,100,"Перепроверь рейтинг турнира 125")
    route(e)
    step(e,action("rating_recheck",{"tournament_id":125}))
    drain(e)
    click(e,101,100,"run")
    step(e)
    assert status(e,100)=="waiting_domain"
    assert d.get(i)[1]=="rechecking"
    assert e.st.conn.execute("SELECT COUNT(*) FROM jc_rating_work WHERE job_id=? AND kind='recheck' AND status='pending'",(i,)).fetchone()[0]==1
    with e.st.conn:
        d.save(i,"verified",p,OWNER)
    e.a.missions.reconcile()
    assert status(e,100)=="waiting_domain"
    p["revision"]=4
    with e.st.conn:
        d.save(i,"verified",p,OWNER)
    e.a.missions.reconcile()
    assert status(e,100)=="plan"

def test_real_schedule_preview_never_claims_production_write(env):
    e=env
    from datetime import datetime,timedelta
    from ops_agent.jackclub.engine import MSK
    now=datetime.now(MSK)
    day=(now+timedelta(days=10)).date()
    source={"id":42,"title":"HONOR & MORE","started_at":now-timedelta(days=1),"status":"INACTIVE","location":"Club","max_participants":30,"max_waitlist":10,"general_rules":"Test","features":[],"icon":"x"}
    with patch.object(e.tools,"read_client",return_value=Mock()),patch("ops_agent.jackclub.transport.history",return_value=[source]):
        v=e.tools.invoke("schedule_preview",{"day":day.isoformat(),"title":source["title"]},{"actor":OWNER,"id":1})
    assert v["data"]["draft"]["source_id"]==42
    assert v["data"]["production_write_available"] is False
    assert not e.st.conn.execute("SELECT 1 FROM jc_jobs").fetchone()


@pytest.mark.parametrize("timeout",[False,True])
def test_production_schedule_receipt_no_replay(env,timeout):
    from datetime import datetime,timedelta
    from ops_agent.jackclub.engine import MSK
    from ops_agent.agent_runtime import hash_value
    e=env
    now=datetime.now(MSK)
    day=(now+timedelta(days=10)).date()
    source={"id":42,"title":"HONOR & MORE","started_at":now-timedelta(days=1),"status":"INACTIVE","location":"Club","max_participants":30,"max_waitlist":10,"general_rules":"Test","features":[],"icon":"x","buy_in":1000,"currency":"RUB","registerable":True}
    fields={k:v for k,v in source.items() if k not in ("id","started_at","status")}
    fields.update(max_participants=40,rating_month=day.replace(day=1).isoformat())
    calls=[]
    receipt={}
    def post(path,payload):
        calls.append(path)
        if path.endswith("preview/"):
            draft={"source_id":42,"source_hash":"a"*64,"started_at":payload["started_at"],"fields":fields,"lifecycle_policy":"legacy-two-minute","partner_policy":"required"}
            receipt.update(draft=draft,preview_hash=hash_value(draft))
            return {"production":True,"draft":draft,"preview_hash":receipt["preview_hash"],"dispatcher_ready":True}
        if path.endswith("publish/"):
            receipt["key"]=payload["idempotency_key"]
            if timeout:
                raise TimeoutError("response lost")
            return {"production":True,"created_id":55,"preview_hash":receipt["preview_hash"]}
        assert payload["idempotency_key"]==receipt["key"]
        actual={"id":55,"started_at":receipt["draft"]["started_at"],**fields}
        return {"production":True,"created_id":55,"preview_hash":receipt["preview_hash"],"original":actual,"current":actual,"dispatch":[{"kind":"start","state":"accepted"},{"kind":"partner","state":"accepted"}]}
    writer=Mock()
    writer.post.side_effect=post
    with patch.object(e.tools,"read_client",return_value=Mock()),patch("ops_agent.jackclub.transport.history",return_value=[source]),patch("ops_agent.jackclub.transport.schedule_writer",return_value=writer):
        msg(e.a,110,"Создай HONOR & MORE, 40 участников")
        route(e)
        step(e,action("schedule_preview",{"day":day.isoformat(),"title":source["title"],"max_participants":40}))
        step(e)
        p=last_step(e,110)
        assert p["state"]=="done"
        step(e,action("tournament_create",{"preview_step":p["id"]}))
        drain(e)
        m=e.a.missions.row(110)
        card=e.st.conn.execute("SELECT text FROM outgoing WHERE id=?",(m["prompt_id"],)).fetchone()[0]
        assert "Места: 40 + 10 резерв" in card
        assert '"max_participants"' not in card
        assert "tournament_create" not in card
        assert receipt["preview_hash"] not in card
        assert e.a.missions.delivered(m) is not None
        assert calls.count("/schedule/publish/")==0
        click(e,111,110,"run")
        step(e)
        assert status(e,110)=="waiting_schedule"
        s=last_step(e,110)
        # Reconstruct a crash after the persisted publish checkpoint.
        with e.st.conn:
            e.st.conn.execute("UPDATE agent_missions SET status='executing' WHERE id=110")
            e.st.conn.execute("UPDATE agent_steps SET state='running' WHERE id=?",(s["id"],))
            e.st.conn.execute("UPDATE agent_schedule_writes SET updated=0 WHERE step_id=?",(s["id"],))
        e.a.missions.recover()
        assert status(e,110)=="waiting_schedule"
        e.a.missions.reconcile_schedule(e.tools)
        assert status(e,110)=="plan"
        assert json.loads(last_step(e,110)["result"])["data"]["tournament_id"]==55
        assert calls.count("/schedule/publish/")==1
        step(e,action(kind="finish",message="Турнир создан, параметры сверены.",evidence=[p["id"],s["id"]]))
        assert status(e,110)=="verified"

def test_schedule_preview_digest_changes_if_request_changes(env):
    e=env
    msg(e.a,120,"Подготовь турнир")
    route(e)
    with e.st.conn:
        e.st.conn.execute("INSERT INTO agent_schedule_previews VALUES(?,?,?,?,?,?)",(555,120,'{"source_id":42}','{"fields":{}}',"a"*64,time.time()))
    m=e.a.missions.row(120)
    s={"tool":"tournament_create","args":'{"preview_step":555}'}
    h=e.a.missions.approval_digest(m,s)
    with e.st.conn:
        e.st.conn.execute("UPDATE agent_schedule_previews SET request=? WHERE step_id=555",('{"source_id":43}',))
    assert h!=e.a.missions.approval_digest(m,s)

def test_ambiguous_yes_does_not_create_new_mission(env):
    e=env
    for i in (130,131):
        msg(e.a,i,"Проверь сложный вопрос")
        route(e,"deep")
        drain(e)
    msg(e.a,132,"Да")
    assert e.a.missions.row(132) is None
    assert status(e,130)==status(e,131)=="wait_model"
    assert not e.st.conn.execute("SELECT 1 FROM agent_steps").fetchone()


def test_voice_confirm_enters_same_mission_and_cannot_replay(env):
    e=env
    from ops_agent.agent_media import callback
    text="Проверь задачи и состояние служб"
    with e.st.conn:
        e.st.conn.execute("INSERT INTO rmedia_optin VALUES(?,1)",(OWNER,))
        e.st.conn.execute("INSERT INTO rmedia_log(update_id,chat_id,sender_id,message_id,kind,status,summary) VALUES(?,?,?,?,?,?,?)",(150,OWNER,OWNER,150,"voice","ok",text))
        oid=e.st.queue("owner-media:150",OWNER,"🎙 Расшифровка (проверь точность):\n"+text+"\n\nПодтверди",markup={"inline_keyboard":[[{"text":"Запустить","callback_data":"agvoice:150"}]]})
    drain(e)
    mid=e.st.conn.execute("SELECT sent_message_id FROM outgoing WHERE id=?",(oid,)).fetchone()[0]
    cb={"data":"agvoice:150","from":{"id":999},"message":{"chat":{"type":"private","id":OWNER},"message_id":mid}}
    callback(e.a.missions,e.a.media_v1,151,cb)
    assert e.a.missions.row(151) is None
    cb["from"]["id"]=OWNER
    callback(e.a.missions,e.a.media_v1,152,cb)
    assert e.a.missions.row(152)["goal"]==text
    callback(e.a.missions,e.a.media_v1,153,cb)
    assert e.a.missions.row(153) is None
    route(e)
    assert status(e,152)=="plan"

def test_voice_requires_exact_delivered_transcript(env):
    e=env
    with e.st.conn:
        e.st.conn.execute("INSERT INTO rmedia_optin VALUES(?,1)",(OWNER,))
        e.st.conn.execute("INSERT INTO rmedia_log(update_id,chat_id,sender_id,message_id,kind,status,summary) VALUES(?,?,?,?,?,?,?)",(160,OWNER,OWNER,160,"voice","ok","Подменённый текст"))
        e.st.queue("owner-media:160",OWNER,"🎙 Расшифровка (проверь точность):\nПроверь задачи\n\nПодтверди")
    drain(e)
    msg(e.a,161,"/voice_apply 160")
    assert e.a.missions.row(161) is None

def test_save_skill_and_reuse_in_later_mission(env):
    e=env
    msg(e.a,170,"Сохрани навык проверки работы клуба")
    route(e)
    args={"name":"club_status","description":"Проверка задач и системы","definition":json.dumps([{"tool":"tasks","args":{}},{"tool":"health","args":{}}])}
    step(e,action("skill_create",args))
    drain(e)
    assert not e.st.conn.execute("SELECT 1 FROM agent_skills").fetchone()
    click(e,171,170,"run")
    step(e)
    row=last_step(e,170)
    assert row["state"]=="done"
    skill_id=json.loads(row["result"])["data"]["skill_id"]
    step(e,action(kind="finish",message="Навык сохранён",evidence=[row["id"]]))
    msg(e.a,172,"Проверь состояние клуба сохранённым способом")
    route(e)
    step(e,action("skill_list"))
    step(e)
    step(e,action("skill_run",{"skill_id":skill_id,"inputs":"{}"}))
    step(e)
    data=json.loads(last_step(e,172)["result"])["data"]
    assert data["complete"] is True
    assert [x["tool"] for x in data["items"]]==["tasks","health"]

@pytest.mark.parametrize("name",["send_chat","tournament_create","skill_run","schedule_preview","shell"])
def test_skill_cannot_expand_permissions(env,name):
    from ops_agent.agent_skills import validate
    with pytest.raises(ToolBlocked):
        validate({"name":"test_skill","description":"Test","definition":json.dumps([{"tool":name,"args":{}}])})

def test_skill_parameters_typed_and_versions_immutable(env):
    e=env
    from ops_agent.agent_skills import create,run
    args={"name":"chat_digest","description":"Chat data","definition":json.dumps([{"tool":"chat_history","args":{"chat":{"input":"chat_id","example":str(STAFF)},"limit":5}}])}
    first=create(e.st.conn,args,{"actor":OWNER,"id":200})
    second=create(e.st.conn,args,{"actor":OWNER,"id":201})
    assert first["data"]["version"]==1 and second["data"]["version"]==2
    with pytest.raises(ToolBlocked):
        run(e.tools,{"skill_id":200,"inputs":json.dumps({"chat_id":True})},{"actor":OWNER,"id":202})
    with pytest.raises(ToolBlocked):
        run(e.tools,{"skill_id":200,"inputs":json.dumps({"chat_id":str(STAFF)})},{"actor":999,"id":202})
    data=run(e.tools,{"skill_id":200,"inputs":json.dumps({"chat_id":str(STAFF)})},{"actor":OWNER,"id":202})
    assert data["data"]["version"]==1

def test_developer_bridge_is_separate_and_requires_exact_approval(env,tmp_path,monkeypatch):
    e=env
    from ops_agent.developer import DeveloperDesk,job_path,load,atomic
    from ops_agent.agent_dev_bridge import tick
    monkeypatch.setenv("HJOPS_DEVELOPER_ENABLED","true")
    root=tmp_path/"dev"
    root.mkdir()
    for d in ("requests","results","control","install_results"):
        (root/d).mkdir()
    e.a.developer=DeveloperDesk(e.s,e.st,root)
    msg(e.a,210,"Предложи новый инструмент для чтения отчёта")
    route(e)
    step(e,action("development_proposal",{"specification":"Добавить чтение нового отчёта"}))
    drain(e)
    assert list((root/"requests").iterdir())==[]
    click(e,211,210,"run")
    step(e)
    s=last_step(e,210)
    assert status(e,210)=="waiting_developer"
    tick(e.a)
    uid=2**61+s["id"]
    job=load(job_path(root,"requests",uid))
    assert job["request"]=="Добавить чтение нового отчёта"
    assert job["kind"]=="proposal"
    atomic(job_path(root,"results",uid),{"id":uid,"epoch":0,"status":"ready"})
    tick(e.a)
    e.a.missions.reconcile()
    assert status(e,210)=="blocked"
    assert last_step(e,210)["state"]=="done"


def test_agent_read_only_flag_rejects_mutation(env,monkeypatch):
    e=env
    monkeypatch.setenv("HJOPS_AGENT_WRITE_ENABLED","false")
    msg(e.a,230,"Поставь задачу Артёму")
    route(e)
    step(e,action("task_create",{"assignee":"Артём","summary":"Проверить склад"}))
    assert status(e,230)=="blocked"
    assert not e.st.conn.execute("SELECT 1 FROM work_items").fetchone()
    msg(e.a,231,"Покажи задачи")
    route(e)
    step(e,action("tasks"))
    step(e)
    assert last_step(e,231)["state"]=="done"

def test_followup_to_finished_mission_starts_new_context_without_approvals(env):
    e=env
    msg(e.a,240,"Проверь задачи")
    route(e)
    step(e,action("tasks"))
    step(e)
    step(e,action(kind="finish",message="Задачи проверены",evidence=[last_step(e,240)["id"]]))
    drain(e)
    mid=e.st.conn.execute("SELECT sent_message_id FROM outgoing WHERE event_key='agent:240:final'").fetchone()[0]
    msg(e.a,241,"А теперь сравни с состоянием служб",reply_to_message={"message_id":mid})
    m=e.a.missions.row(241)
    assert m["status"]=="plan" and m["tier"]=="fast" and m["active_step"] is None
    ctx=json.loads(m["context"])
    assert ctx[0]["previous_mission"]==240
    assert "Задачи проверены" in ctx[0]["previous_answer"]
    calls_before=len(e.model.calls)
    step(e,action("tasks"))
    assert len(e.model.calls)-calls_before==1
    step(e)
    step(e,action(kind="finish",message="Сравнение готово",evidence=[last_step(e,241)["id"]]))
    assert status(e,241)=="answered"


def test_plain_language_followup_without_reply_inherits_latest_delivered_context(env):
    e=env
    msg(e.a,242,"Проверь задачи")
    route(e)
    step(e,action("tasks"))
    step(e)
    step(e,action(kind="finish",message="Задачи проверены",evidence=[last_step(e,242)["id"]]))
    drain(e)
    final=e.st.conn.execute("SELECT id,sent_message_id FROM outgoing WHERE event_key='agent:242:final'").fetchone()
    assert final and final["sent_message_id"]
    calls_before=len(e.model.calls)
    # No reply_to_message and no hard-coded referential phrase.
    msg(e.a,243,"Сравни это с прошлой неделей и объясни, что изменилось")
    m=e.a.missions.row(243)
    assert m["status"]=="plan" and m["tier"]=="fast" and m["active_step"] is None
    assert len(e.model.calls)==calls_before
    ctx=json.loads(m["context"])
    assert ctx[0]["previous_mission"]==242
    assert "Задачи проверены" in ctx[0]["previous_answer"]
    assert ctx[0]["owner_followup"]=="Сравни это с прошлой неделей и объясни, что изменилось"
    assert not e.st.conn.execute("SELECT 1 FROM agent_steps WHERE mission_id=243").fetchone()


def test_plain_language_followup_does_not_bind_or_inherit_context_while_another_mission_is_active(env):
    from unittest.mock import patch
    e=env
    msg(e.a,244,"Проверь задачи")
    route(e)
    step(e,action("tasks"))
    step(e)
    step(e,action(kind="finish",message="Задачи проверены",evidence=[last_step(e,244)["id"]]))
    drain(e)
    final=e.st.conn.execute("SELECT id,sent_message_id FROM outgoing WHERE event_key='agent:244:final'").fetchone()
    assert final and final["sent_message_id"]
    # A non-waiting plan mission must block implicit continuation.
    assert e.a.missions.admit(245,"Другая активная миссия")
    e.a.missions.set(245,"plan",tier="fast",recommended="fast")
    message={"chat":{"type":"private","id":OWNER},"from":{"id":OWNER,"is_bot":False}}
    with patch("ops_agent.owner_report_context.mission_context",
               return_value=[{"context_candidate":True,"previous_mission":244}]):
        assert e.a.missions.create(246,"Сравни это с прошлой неделей",message)
    separate=e.a.missions.row(246)
    assert separate is not None and separate["status"]=="route"
    assert json.loads(separate["context"])==[]
    assert e.a.missions.row(245)["status"]=="plan"


def test_contextual_report_reply_starts_fast_plan_without_route(env,monkeypatch):
    from unittest.mock import patch
    e=env
    message={"chat":{"type":"private","id":e.s.owner_user_id},
             "from":{"id":e.s.owner_user_id,"is_bot":False},
             "reply_to_message":{"message_id":8800}}
    with patch("ops_agent.owner_report_context.mission_context",
               return_value=[{"tournament_id":132,"report_revision":4,"report_message_id":8800}]):
        assert e.a.missions.create(8801,"Продолжи разбор отчёта",message)
    mission=e.a.missions.row(8801)
    assert mission["status"]=="plan" and mission["tier"]=="fast"
    assert json.loads(mission["context"])[0]["report_message_id"]==8800
    assert not e.model.calls
    step(e,action("health"))
    assert len(e.model.calls)==1


def test_file_ingestion_cross_tool_document_delivery(env,monkeypatch):
    e=env
    monkeypatch.setenv("HJOPS_FILES_ENABLED","true")
    e.a.files.download=Mock(return_value="Игрок,Очки\nТест,125\n".encode())
    msg(e.a,300,"",document={"file_id":"telegram-file","file_name":"rating.csv","file_size":24})
    assert e.a.missions.row(300) is None
    assert e.st.conn.execute("SELECT name FROM agent_sources WHERE id=300").fetchone()[0]=="rating.csv"
    msg(e.a,301,"Сопоставь файл с задачами и сделай отчёт")
    route(e)
    step(e,action("attachment_read",{"source_id":300}))
    step(e)
    s=last_step(e,301)
    assert s["state"]=="done"
    assert "125" in json.loads(s["result"])["data"]["text_segments"][0]
    step(e,action("tasks"))
    step(e)
    assert len(json.loads(e.model.calls[-1]["input"])["prior_steps"])==1
    plan={"title":"Отчёт","sections":[],"tables":[{"name":"Рейтинг","rows":[["Игрок","Очки"],["Тест",125]]}]}
    step(e,action("artifact_render",{"format":"xlsx","name":"report","plan":json.dumps(plan,ensure_ascii=False)}))
    step(e)
    artifact_step=last_step(e,301)
    assert artifact_step["state"]=="done"
    data=json.loads(artifact_step["result"])["data"]
    assert data["delivery"]=="not_sent"
    step(e,action("artifact_send",{"artifact_id":data["artifact_id"],"sha":data["sha"],"chat":str(EXPRESS),"caption":"Отчёт по файлу"}))
    drain(e)
    assert not any(c[0]=="sendDocument" for c in e.tg.calls)
    click(e,302,301,"run")
    step(e)
    assert status(e,301)=="waiting_delivery"
    drain(e)
    e.a.missions.reconcile()
    assert status(e,301)=="plan"
    sent=[v for method,v in e.tg.calls if method=="sendDocument"]
    assert len(sent)==1 and sent[0]["chat_id"]==EXPRESS
    from ops_agent.filedesk import read_document
    assert "125" in read_document(sent[0]["name"],sent[0]["data"])[0]
    drain(e)
    assert len([v for method,v in e.tg.calls if method=="sendDocument"])==1

def test_photo_becomes_mission_evidence_metered(env,monkeypatch):
    e=env
    monkeypatch.setenv("HJOPS_VISION_MODEL","test-standard")
    rates=json.loads(__import__("os").environ["HJOPS_API_RATES_JSON"])
    rates["test-standard"]["media_reserve_usd"]=0.05
    monkeypatch.setenv("HJOPS_API_RATES_JSON",json.dumps(rates))
    with e.st.conn:
        e.st.conn.execute("INSERT INTO rmedia_optin VALUES(?,1)",(OWNER,))
    e.a.media_v1.download=Mock(return_value=b"\x89PNG\r\n\x1a\nimage-fixture")
    msg(e.a,310,"Изучи фотографию расписания",photo=[{"file_id":"photo"}])
    route(e)
    step(e,action("attachment_visual",{"source_id":310,"question":"Что написано?"}))
    step(e,"Видно расписание")
    data=json.loads(last_step(e,310)["result"])["data"]
    assert data["source_id"]==310 and "расписание" in data["analysis"]
    with connection() as db:
        assert db.execute("SELECT COUNT(*) FROM api_mission_usage WHERE mission='jack6:456:310'").fetchone()[0]==3
    assert "image-fixture" not in json.dumps(e.a.missions.evidence(310))

def test_attachment_reply_continues_question(env,monkeypatch):
    e=env
    monkeypatch.setenv("HJOPS_FILES_ENABLED","true")
    msg(e.a,320,"Проверь таблицу")
    route(e)
    step(e,action(kind="ask",message="Пришли таблицу"))
    drain(e)
    m=e.a.missions.row(320)
    mid=e.st.conn.execute("SELECT sent_message_id FROM outgoing WHERE id=?",(m["prompt_id"],)).fetchone()[0]
    e.a.files.download=Mock(return_value=b"a,b\n1,2\n")
    msg(e.a,321,"",document={"file_id":"f","file_name":"test.csv"},reply_to_message={"message_id":mid})
    assert status(e,320)=="plan" and e.a.missions.row(321) is None
    assert json.loads(e.a.missions.row(320)["context"])[0]["attachment_id"]==321

def test_artifact_tamper_and_invalid_plan(env,monkeypatch):
    e=env
    monkeypatch.setenv("HJOPS_FILES_ENABLED","true")
    from ops_agent.agent_documents import parse_plan,render,send
    with pytest.raises(ToolBlocked):
        parse_plan('{"title":"t","sections":[],"tables":[{"name":"t","rows":[[true]]}]}')
    plan={"title":"t","sections":[{"heading":"h","paragraphs":["text"]}],"tables":[]}
    v=render(e.tools,{"format":"txt","name":"report","plan":json.dumps(plan)},{"id":700,"actor":OWNER,"mission_id":701})["data"]
    with e.st.conn:
        e.st.conn.execute("UPDATE agent_artifacts SET data=? WHERE id=700",(b"tamper",))
    with pytest.raises(ToolBlocked):
        send(e.tools,{"artifact_id":700,"sha":v["sha"],"chat":"owner","caption":"test"},{"id":702,"actor":OWNER,"mission_id":701})


def test_confirmed_voice_answer_updates_same_mission(env):
    e=env
    from ops_agent.agent_media import remember_anchor,callback
    msg(e.a,330,"Сверь склад")
    route(e)
    step(e,action(kind="ask",message="Какой склад?"))
    drain(e)
    m=e.a.missions.row(330)
    mid=e.st.conn.execute("SELECT sent_message_id FROM outgoing WHERE id=?",(m["prompt_id"],)).fetchone()[0]
    with e.st.conn:
        e.st.conn.execute("INSERT INTO rmedia_optin VALUES(?,1)",(OWNER,))
        e.st.conn.execute("INSERT INTO rmedia_log(update_id,chat_id,sender_id,message_id,kind,status,summary) VALUES(?,?,?,?,?,?,?)",(331,OWNER,OWNER,331,"voice","ok","Бар"))
        assert remember_anchor(e.st.conn,OWNER,331,{"reply_to_message":{"message_id":mid}})
        oid=e.st.queue("owner-media:331",OWNER,"🎙 Расшифровка (проверь точность):\nБар\n\nПодтверди",markup={"inline_keyboard":[[{"text":"Продолжить","callback_data":"agvoice:331"}]]})
    drain(e)
    card=e.st.conn.execute("SELECT sent_message_id FROM outgoing WHERE id=?",(oid,)).fetchone()[0]
    callback(e.a.missions,e.a.media_v1,332,{"data":"agvoice:331","from":{"id":OWNER},"message":{"chat":{"type":"private","id":OWNER},"message_id":card}})
    assert status(e,330)=="plan" and e.a.missions.row(332) is None
    assert json.loads(e.a.missions.row(330)["context"])[0]["owner_answer"]=="Бар"

@pytest.mark.parametrize("ext",["docx","pdf","xlsx","pptx","csv","tsv","txt","md","json"])
def test_all_existing_document_formats_render_and_read(env,monkeypatch,ext):
    e=env
    monkeypatch.setenv("HJOPS_FILES_ENABLED","true")
    from ops_agent.agent_documents import render
    from ops_agent.filedesk import read_document
    plan={"title":"Отчёт","sections":[{"heading":"Сводка","paragraphs":["Тест"]}],"tables":[{"name":"Таблица","rows":[["Игрок","Очки"],["Тест",125]]}]}
    v=render(e.tools,{"format":ext,"name":"report","plan":json.dumps(plan,ensure_ascii=False)},{"id":900,"actor":OWNER,"mission_id":901})
    data=e.st.conn.execute("SELECT data,name FROM agent_artifacts WHERE id=900").fetchone()
    assert "125" in read_document(data["name"],data["data"])[0]
    assert v["data"]["readback"]=="nonempty"


def test_referential_followup_before_model_choice_keeps_mission_and_card(env):
    e=env
    msg(e.a,940,"Проверь состояние клуба")
    route(e,"deep")
    drain(e)
    before=e.a.missions.row(940)
    msg(e.a,941,"А какие из этих проблем ты считаешь наиболее критичными и почему?")
    assert e.a.missions.row(941) is None
    m=e.a.missions.row(940)
    assert m["status"]=="wait_model" and m["revision"]==before["revision"]
    assert m["prompt_hash"]==before["prompt_hash"] and m["updated"]==before["updated"]
    assert "критичными" in json.loads(m["context"])[0]["owner_answer"]
    drain(e)
    click(e,942,940,"standard")
    assert status(e,940)=="plan"
    step(e,action("health"))
    step(e)
    step(e,action(kind="finish",message="Проверено",evidence=[last_step(e,940)["id"]]))
    assert status(e,940)=="answered"

def test_unanchored_referential_after_delivered_report(env):
    e=env
    msg(e.a,950,"Проверь задачи")
    route(e)
    step(e,action("tasks"))
    step(e)
    step(e,action(kind="finish",message="Задачи проверены",evidence=[last_step(e,950)["id"]]))
    drain(e)
    msg(e.a,951,"А какие из этих проблем самые критичные?")
    m=e.a.missions.row(951)
    assert m["status"]=="plan" and m["tier"]=="fast" and m["active_step"] is None
    assert json.loads(m["context"])[0]["previous_mission"]==950

def test_invalid_model_decision_corrected_once_same_budget(env):
    e=env
    msg(e.a,960,"Проверь состояние")
    route(e)
    e.model.answers.extend([action("health",message="a"*2001),action("health")])
    step(e)
    assert status(e,960)=="execute"
    assert json.loads(e.model.calls[-1]["input"])["validation_error"]=="message_length_or_safety"
    assert e.st.conn.execute("SELECT COUNT(*) FROM agent_calls WHERE mission_id=960 AND state='invalid'").fetchone()[0]==1
    assert e.st.conn.execute("SELECT COUNT(*) FROM agent_steps WHERE mission_id=960").fetchone()[0]==1
    with connection() as db:
        assert db.execute("SELECT COUNT(*) FROM api_mission_usage WHERE mission='jack6:456:960'").fetchone()[0]==3
    step(e)
    assert last_step(e,960)["state"]=="done"

def test_invalid_model_decision_stops_after_one_correction(env):
    e=env
    msg(e.a,970,"Проверь состояние")
    route(e)
    e.model.answers.extend([action("health",message="a"*2001),action("health",message="a"*2001)])
    step(e)
    assert status(e,970)=="blocked"
    assert "дважды" in e.a.missions.row(970)["final"]
    assert not last_step(e,970)

def test_referential_pending_multiple_missions_never_guesses(env):
    e=env
    for i in (980,981):
        msg(e.a,i,"Проверь сложный вопрос")
        route(e,"deep")
        drain(e)
    msg(e.a,982,"А какие из этих проблем самые критичные?")
    assert e.a.missions.row(982) is None
    assert status(e,980)==status(e,981)=="wait_model"
    assert not last_step(e,980) and not last_step(e,981)


def test_jack61a_temporal_evidence():
    from datetime import datetime
    from ops_agent.operational_context import attendance_evidence, deadline_evidence, is_test_source
    before=datetime.fromisoformat("2026-12-04T10:04:00+03:00")
    after=datetime.fromisoformat("2026-12-04T14:00:00+03:00")
    assert attendance_evidence(None,before)["confirmation_state"]=="not_due"
    assert attendance_evidence(None,after)["confirmation_state"]=="not_confirmed"
    assert attendance_evidence(None,after)["physical_absence_verified"] is False
    assert attendance_evidence("present",before)["confirmation_state"]=="present"
    assert is_test_source("/test@Example_bot поручение")
    assert not is_test_source("Проверить /test@Example_bot")
    assert not is_test_source("/testing")
    d=deadline_evidence(None,"Доставить завтра до 18:00","2026-12-01 10:30:30",before)
    assert d["candidate_moscow"]=="2026-12-02T18:00:00+03:00"
    assert d["overdue"] is None
    assert deadline_evidence("2026-12-02T15:00:00+00:00","","",before)["overdue"] is True
    assert deadline_evidence(None,"завтра до 99:00","2026-12-01 10:30:30",before)["kind"]=="not_recorded"
    # Relative date is based on Moscow day, not the UTC date of creation.
    d=deadline_evidence(None,"завтра до 18:00","2026-12-01 22:30:30",before)
    assert d["candidate_moscow"]=="2026-12-03T18:00:00+03:00"


def test_jack61a_task_view_includes_native_issue_excludes_explicit_tests(env):
    e=env
    db=e.st.conn
    for uid,source,status in [(901,"/test@Example_bot Доставить два ящика воды","approved"),
                              (902,"Не принимать ящик по накладной","approved"),
                              (903,"Закрытая задача","done")]:
        db.execute("""INSERT INTO work_items(update_id,source_chat_id,source_message_id,
            source_type,source_text,summary,category,priority,status)
            VALUES(?,?,?,?,?,?,?,?,?)""",(uid,STAFF,uid,"operations",source,source,"operations","normal",status))
    tid=db.execute("SELECT id FROM work_items WHERE update_id=902").fetchone()[0]
    db.execute("INSERT INTO r14_tasks(item_id,user_id,issue) VALUES(?,?,?)",(tid,201,"Уже принят за вычетом 4 бутылок"))
    data=e.tools.tasks({}, {})["data"]
    assert data["excluded_explicit_tests"]==1
    assert len(data["items"])==1
    item=data["items"][0]
    assert item["id"]==tid and item["status"]=="approved"
    assert item["operational_status"]=="Есть проблема"
    assert item["issue"]=="Уже принят за вычетом 4 бутылок"
    assert item["deadline"]["overdue"] is None
    assert item["source_message_id"]==902
    assert db.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==3
    assert db.execute("SELECT status FROM work_items WHERE update_id=901").fetchone()[0]=="approved"


def test_jack61a_plan_receives_clock(env):
    e=env
    msg(e.a,904,"Проверь текущее состояние сотрудников")
    route(e)
    step(e,action("staff"))
    context=json.loads(e.model.calls[-1]["input"])
    assert context["now_moscow"].endswith("+03:00")
    assert context["today_moscow"]==context["now_moscow"][:10]
    step(e)
    employees=json.loads(last_step(e,904)["result"])["data"]["employees"]
    assert len(employees)==2
    assert all(x["confirmation_state"] in ("not_due","not_confirmed") for x in employees)
    assert all(x["physical_absence_verified"] is False for x in employees)


def _seed_jack61_task(e,uid=1901,source="Не принимать повреждённый ящик"):
    db=e.st.conn
    db.execute("""INSERT INTO work_items(update_id,source_chat_id,source_message_id,
       source_type,source_text,summary,category,priority,status)
       VALUES(?,?,?,?,?,?,?,?,?)""",(uid,STAFF,uid,"operations",source,source,"operations","normal","approved"))
    tid=db.execute("SELECT id FROM work_items WHERE update_id=?",(uid,)).fetchone()[0]
    db.execute("INSERT INTO r14_tasks(item_id,user_id,issue) VALUES(?,?,?)",(tid,201,"Уже принят"))
    db.commit()
    return tid


def test_jack61_local_resolution_requires_approval_and_preserves_cancellation(env,monkeypatch):
    e=env
    monkeypatch.setenv("HJOPS_AGENT_WRITE_ENABLED","false")
    monkeypatch.setenv("HJOPS_AGENT_LOCAL_WRITE_ENABLED","true")
    tid=_seed_jack61_task(e)
    msg(e.a,1902,"Отмени поручение по приёмке, вопрос уже решён")
    route(e)
    step(e,action("task_snapshot",{"task_id":tid}))
    step(e)
    snapshot=json.loads(last_step(e,1902)["result"])["data"]
    args={"task_id":tid,"fingerprint":snapshot["fingerprint"],"outcome":"cancelled","reason":"Вопрос закрыт руководителем"}
    step(e,action("task_resolve",args))
    drain(e)
    assert status(e,1902)=="wait_approval"
    assert e.st.get_item(tid)["status"]=="approved"
    click(e,1903,1902,"run",actor=999)
    assert status(e,1902)=="wait_approval"
    click(e,1904,1902,"run")
    step(e)
    r=last_step(e,1902)
    assert r["state"]=="done"
    assert e.st.get_item(tid)["status"]=="rejected"
    assert json.loads(r["result"])["data"]["outcome"]=="cancelled"
    assert e.st.conn.execute("SELECT action FROM task_history WHERE item_id=? ORDER BY id DESC",(tid,)).fetchone()[0]=="owner_cancelled"
    assert e.tools.tasks({}, {})["data"]["items"]==[]
    with pytest.raises(ToolBlocked):
        e.tools.invoke("send_chat",{"chat":str(STAFF),"text":"Не разрешено"},{"actor":OWNER})


def test_jack61_stale_task_snapshot_and_test_completion_blocked(env):
    e=env
    tid=_seed_jack61_task(e)
    args={"task_id":tid,"fingerprint":e.tools.task_snapshot({"task_id":tid},{})["data"]["fingerprint"],
          "outcome":"completed","reason":"Владелец подтвердил выполнение"}
    with e.st.conn:
        e.st.conn.execute("UPDATE r14_tasks SET issue='Новое возражение' WHERE item_id=?",(tid,))
    with pytest.raises(ToolBlocked):
        e.tools.task_resolve(args,{"actor":OWNER})
    assert e.st.get_item(tid)["status"]=="approved"
    test_id=_seed_jack61_task(e,1905,"/test@Example_bot Доставить воду")
    args.update(task_id=test_id,fingerprint=e.tools.task_snapshot({"task_id":test_id},{})["data"]["fingerprint"])
    with pytest.raises(ToolBlocked):
        e.tools.task_resolve(args,{"actor":OWNER})
    assert e.st.get_item(test_id)["status"]=="approved"


def test_jack61_knowledge_uses_existing_store_and_stale_guard(env):
    e=env
    key="razovoe_poruchenie"
    rec=e.tools.knowledge_entry({"key":key},{})["data"]
    args={"key":key,"fingerprint":rec["fingerprint"],"value":"Разовое поручение не устанавливает норматив."}
    assert e.tools.knowledge_save(args,{"actor":OWNER})["data"]["saved"]
    assert e.tools.knowledge({"query":"норматив"},{})["data"]["items"][0]["value"]==args["value"]
    with pytest.raises(ToolBlocked):
        e.tools.knowledge_save(dict(args,value="Новая неподтверждённая версия"),{"actor":OWNER})
    assert e.tools.knowledge_entry({"key":key},{})["data"]["current"]["value"]==args["value"]


def test_jack61_rating_publication_read_only(env,monkeypatch):
    e=env
    mock=Mock()
    mock.get.return_value={"item":{"id":122,"status":"finished"}}
    mock.pages.return_value=iter([{"user_id":1,"rankings_calculated":True},{"user_id":2,"rankings_calculated":False}])
    monkeypatch.setattr(e.tools,"read_client",lambda:mock)
    d=e.tools.rating_publication({"tournament_id":122},{})["data"]
    assert d["calculated_records"]==1 and d["participant_records"]==2
    assert d["publication_evidence"]=="calculated_rows_present"
    assert d["correctness_verified"] is False
    assert not mock.post.called
    assert "user_id" not in json.dumps(d)


def test_jack61_auto_reasoning_and_independent_review(env,monkeypatch):
    e=env
    monkeypatch.setenv("HJOPS_AGENT_AUTO_REASONING","true")
    monkeypatch.setenv("HJOPS_AGENT_REVIEW_ENABLED","true")
    msg(e.a,1910,"Что с подтверждением смены?")
    route(e,"deep")
    assert status(e,1910)=="plan"
    step(e,action("staff"))
    step(e)
    sid=last_step(e,1910)["id"]
    e.model.answers.extend([
        action(kind="finish",message="Оба сотрудника отсутствуют.",evidence=[sid]),
        {"verdict":"revise","message":"Физическое отсутствие сотрудников не подтверждено.","evidence":[sid]}
    ])
    step(e)
    assert status(e,1910)=="answered"
    assert "Физическое отсутствие сотрудников не подтверждено" in e.a.missions.row(1910)["final"]
    assert e.st.conn.execute("SELECT COUNT(*) FROM agent_calls WHERE mission_id=1910 AND phase='review'").fetchone()[0]==1
    assert not e.model.answers


def test_jack61_group_resolution_is_atomic(env):
    e=env
    first=_seed_jack61_task(e,1920,"Отложить повреждённый ящик")
    second=_seed_jack61_task(e,1921,"Не принимать ящик по накладной")
    def decision(tid,outcome):
        return {"task_id":tid,"fingerprint":e.tools.task_snapshot({"task_id":tid},{})["data"]["fingerprint"],
                "outcome":outcome,"reason":"Решение владельца"}
    a,b=decision(first,"completed"),decision(second,"cancelled")
    with e.st.conn:
        e.st.conn.execute("UPDATE r14_tasks SET issue='Новое сообщение' WHERE item_id=?",(second,))
    with pytest.raises(ToolBlocked):
        e.tools.task_resolve_group({"decisions":json.dumps([a,b],ensure_ascii=False)},{"actor":OWNER})
    assert e.st.get_item(first)["status"]==e.st.get_item(second)["status"]=="approved"
    b=decision(second,"cancelled")
    d=e.tools.task_resolve_group({"decisions":json.dumps([a,b],ensure_ascii=False)},{"actor":OWNER})["data"]
    assert d["atomic"] is True
    assert e.st.get_item(first)["status"]=="done"
    assert e.st.get_item(second)["status"]=="rejected"
    assert e.st.conn.execute("SELECT COUNT(*) FROM task_history WHERE action IN ('owner_completed','owner_cancelled')").fetchone()[0]==2


def test_jack61_explicit_test_does_not_enter_live_context(env):
    e=env
    msg(e.a,1930,"/test@Example_bot Артём, доставь два ящика воды",actor=OWNER,chat=STAFF)
    assert e.st.conn.execute("SELECT 1 FROM processed_updates WHERE update_id=1930").fetchone()
    assert not e.st.conn.execute("SELECT 1 FROM work_items WHERE update_id=1930").fetchone()
    assert not e.st.conn.execute("SELECT 1 FROM observations WHERE message_id=1930 AND chat_id=?",(STAFF,)).fetchone()


def test_jack61_approved_knowledge_present_in_new_mission(env):
    e=env
    key="evidence_rule"
    e.tools.knowledge_save({"key":key,"fingerprint":e.tools.knowledge_entry({"key":key},{})["data"]["fingerprint"],
                            "value":"Разовое поручение не является нормативом."},{"actor":OWNER})
    msg(e.a,1940,"Проверь состояние клуба")
    route(e)
    step(e,action("tasks"))
    ctx=json.loads(e.model.calls[-1]["input"])
    assert any(r["key"]==key for r in ctx["approved_business_knowledge"])


def test_jack61_retire_preliminary_rating_without_claiming_verified(env):
    e=env
    desk=e.tools.domain().jackclub
    with e.st.conn:
        jid=desk.create("rating","tables",{"tid":122,"title":"3 Card Holdem!","revision":0},OWNER)
    row=next(x for x in e.tools.rating_jobs({}, {})["data"] if x["job_id"]==jid)
    args={"job_id":jid,"fingerprint":row["fingerprint"],"reason":"Расчёт выполнен другим способом; старую операцию отменить"}
    d=e.tools.rating_abandon_local(args,{"actor":OWNER})["data"]
    assert d["local_state"]=="superseded" and not d["miniapp_changed"] and not d["correctness_verified"]
    assert desk.get(jid)[1]=="superseded"
    with pytest.raises(ToolBlocked):
        e.tools.rating_abandon_local(args,{"actor":OWNER})
    with e.st.conn:
        other=desk.create("rating","tables",{"tid":123,"revision":0,"write_wire":{"attempted":True}},OWNER)
    row=next(x for x in e.tools.rating_jobs({}, {})["data"] if x["job_id"]==other)
    with pytest.raises(ToolBlocked):
        e.tools.rating_abandon_local(dict(args,job_id=other,fingerprint=row["fingerprint"]),{"actor":OWNER})
    assert desk.get(other)[1]=="tables"


def test_jack611_proposal_does_not_finish_before_owner_decision(env):
    e=env
    tid=_seed_jack61_task(e,2100,"Не принимать ящик по накладной")
    msg(e.a,2101,"Предложи корректно закрыть вопрос с ящиком")
    route(e)
    step(e,action("task_snapshot",{"task_id":tid}))
    step(e)
    snap=json.loads(last_step(e,2101)["result"])["data"]
    step(e,action(kind="finish",message="Предлагаю отменить поручение. Подтверди, если согласен.",evidence=[last_step(e,2101)["id"]]))
    assert status(e,2101)=="wait_question"
    drain(e)
    msg(e.a,2102,"да, подтверждаю закрытие!")
    assert e.a.missions.row(2102) is None
    assert status(e,2101)=="plan"
    assert "подтверждаю закрытие" in json.loads(e.a.missions.row(2101)["context"])[-1]["owner_answer"]
    assert e.st.get_item(tid)["status"]=="approved"
    step(e,action("task_resolve",{"task_id":tid,"fingerprint":snap["fingerprint"],"outcome":"cancelled","reason":"Приёмка состоялась"}))
    assert status(e,2101)=="wait_approval"
    drain(e)
    msg(e.a,2103,"да, подтверждаю закрытие!")
    assert status(e,2101)=="execute"
    assert e.a.missions.row(2103) is None
    step(e)
    assert e.st.get_item(tid)["status"]=="rejected"
    assert last_step(e,2101)["state"]=="done"


def test_jack611_existing_terminal_report_continues_without_write_approval(env):
    e=env
    msg(e.a,2110,"Предложи закрытие двух связанных поручений")
    route(e)
    # Simulate the legacy bug: a delivered report from the previous release
    # already has terminal status despite requesting owner confirmation.
    with e.st.conn:
        e.a.missions.terminal(2110,"answered","Предлагаю отменить обе задачи. Подтверди закрытие.")
    drain(e)
    msg(e.a,2111,"да, подтверждаю закрытие!")
    m=e.a.missions.row(2111)
    assert m["status"]=="plan" and m["tier"]=="fast" and m["active_step"] is None
    ctx=json.loads(m["context"])[0]
    assert ctx["previous_mission"]==2110
    assert "обе задачи" in ctx["previous_answer"]
    assert ctx["owner_followup"]=="да, подтверждаю закрытие!"
    assert not e.st.conn.execute("SELECT 1 FROM agent_step_approvals").fetchone()


def test_jack611_unanchored_confirmation_does_not_guess_past_notification(env):
    e=env
    msg(e.a,2120,"Предложи решение")
    route(e)
    with e.st.conn:
        e.a.missions.terminal(2120,"answered","Предлагаю закрыть поручение.")
    drain(e)
    with e.st.conn:
        e.st.queue("unrelated-notice",OWNER,"Новая служебная сводка")
    # Use a real delivered intervening notification with a distinct ID.
    with e.st.conn:
        e.st.conn.execute("UPDATE outgoing SET sent_at=CURRENT_TIMESTAMP,sent_message_id=9999 WHERE event_key='unrelated-notice'")
    msg(e.a,2121,"да, подтверждаю закрытие!")
    assert e.a.missions.row(2121) is None
    assert not e.st.conn.execute("SELECT 1 FROM agent_step_approvals").fetchone()


def test_jack611_close_confirmation_cannot_approve_unrelated_write(env):
    e=env
    msg(e.a,2130,"Создай поручение по складу")
    route(e)
    step(e,action("task_create",{"assignee":"Артём","summary":"Проверить склад"}))
    drain(e)
    msg(e.a,2131,"да, подтверждаю закрытие!")
    assert status(e,2130)=="wait_approval"
    assert e.a.missions.row(2131) is None
    assert not e.st.conn.execute("SELECT 1 FROM agent_step_approvals").fetchone()
    assert not e.st.conn.execute("SELECT 1 FROM work_items").fetchone()


@pytest.fixture
def local_env(env,monkeypatch):
    for k in ("HJOPS_AGENT_DETERMINISTIC_ENABLED","HJOPS_AGENT_LOCAL_WRITE_ENABLED","HJOPS_AGENT_SCHEDULE_WRITE_ENABLED","HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED"):
        monkeypatch.setenv(k,"true")
    monkeypatch.setenv("HJOPS_AGENT_WRITE_ENABLED","false")
    return env

def test_jack62_parse_explicit_tournament():
    from datetime import datetime
    from ops_agent.jackclub.engine import MSK
    from ops_agent.agent_workflows import resolve_workflow as parse
    now=datetime(2026,12,4,11,tzinfo=MSK)
    for text in ("Джек, создай турнир HONOR & MORE на 23 декабря","Создай на 23 декабря турнир HONOR & MORE","Создай турнир 23.12.2026 HONOR & MORE","Создай турнир HONOR & MORE на 2026-12-23"):
        p=parse(text,now)
        assert p["kind"]=="schedule" and p["publish"] and p["args"]=={"day":"2026-12-23","title":"HONOR & MORE"}
    assert parse("Джек, создай турнир HONOR & MORE! на 23 декабря",now)["args"]["title"]=="HONOR & MORE!"
    assert parse("Подготовь турнир HONOR & MORE на 23 декабря в 20:10",now)["publish"] is False
    assert parse("Создай турнир HONOR & MORE на 23 декабря в 20:10",now)["args"]["clock"]=="20:10"
    assert parse("Создай турнир HONOR & MORE на 23 декабря, но увеличь лимит",now) is None
    assert parse("Посмотри, почему не создался турнир",now) is None
    assert parse("Создай турнир HONOR & MORE на 3 января",now)["args"]["day"]=="2027-01-03"

def test_jack62_local_reads_zero_model_calls(local_env):
    e=local_env
    msg(e.a,2200,"Джек, покажи открытые задачи")
    assert e.a.missions.row(2200)["tier"]=="local"
    step(e)
    step(e)
    step(e)
    assert status(e,2200)=="answered"
    assert "Открытых реальных поручений" in e.a.missions.row(2200)["final"]
    assert e.model.calls==[]
    assert "Вызовы модели из готовых миссий: 0" in e.a.missions.workflow_stats()
    msg(e.a,2209,"/workflow_stats")
    report=e.st.conn.execute("SELECT text FROM outgoing WHERE event_key='agent-workflow-stats:2209'").fetchone()[0]
    assert "Вызовы модели из готовых миссий: 0" in report
    assert not e.model.calls

def test_jack62_unknown_goal_preserves_model_routing(local_env):
    e=local_env
    msg(e.a,2201,"Разберись, почему работа клуба стоит")
    assert status(e,2201)=="route"
    route(e)
    assert e.model.calls

def test_jack62_local_task_cancel_only_after_approval(local_env):
    e=local_env
    tid=_seed_jack61_task(e,2202)
    msg(e.a,2203,f"Отмени задачу #{tid}: вопрос утратил актуальность")
    step(e)
    step(e)
    step(e)
    drain(e)
    assert status(e,2203)=="wait_approval"
    assert e.st.get_item(tid)["status"]=="approved"
    click(e,2204,2203,"run",actor=999)
    assert status(e,2203)=="wait_approval"
    click(e,2205,2203,"run")
    step(e)
    step(e)
    assert status(e,2203)=="verified" and e.st.get_item(tid)["status"]=="rejected"
    assert not e.model.calls

@pytest.mark.parametrize("mode",["success","duplicate","read_only","changed","preview_only"])
def test_jack62_deterministic_production_schedule(local_env,mode,monkeypatch):
    from datetime import datetime,timedelta
    from ops_agent.jackclub.engine import MSK
    from ops_agent.agent_runtime import hash_value
    e=local_env
    now=datetime.now(MSK)
    day=(now+timedelta(days=10)).date()
    source={"id":42,"title":"HONOR & MORE","started_at":now-timedelta(days=1),"status":"INACTIVE","location":"Club","max_participants":30,"max_waitlist":10,"general_rules":"Test","features":["X"],"icon":"icons/sample.png","buy_in":1000,"currency":"RUB","registerable":True}
    fields={k:v for k,v in source.items() if k not in ("id","started_at","status")}
    fields["rating_month"]=day.replace(day=1).isoformat()
    calls=[]
    receipt={}
    def post(path,payload):
        calls.append(path)
        if path.endswith("preview/"):
            draft={"source_id":42,"source_hash":"a"*64,"started_at":payload["started_at"],"fields":fields,"lifecycle_policy":"legacy-two-minute","partner_policy":"required"}
            receipt.update(draft=draft,preview_hash=hash_value(draft))
            return {"production":True,"draft":draft,"preview_hash":receipt["preview_hash"],"dispatcher_ready":True}
        if path.endswith("publish/"):
            receipt["key"]=payload["idempotency_key"]
            return {"production":True,"created_id":55,"preview_hash":receipt["preview_hash"]}
        assert payload["idempotency_key"]==receipt["key"]
        actual={"id":55,"started_at":receipt["draft"]["started_at"],**fields}
        return {"production":True,"created_id":55,"preview_hash":receipt["preview_hash"],"original":actual,"current":actual,"dispatch":[{"kind":"start","state":"accepted"},{"kind":"partner","state":"accepted"}]}
    writer=Mock()
    writer.post.side_effect=post
    history=[source]
    if mode=="duplicate":
        history.append(dict(source,id=43,started_at=datetime.combine(day,now.time(),MSK)))
    if mode=="read_only":
        monkeypatch.setenv("HJOPS_AGENT_SCHEDULE_WRITE_ENABLED","false")
    with patch.object(e.tools,"read_client",return_value=Mock()),patch("ops_agent.jackclub.transport.history",return_value=history),patch("ops_agent.jackclub.transport.schedule_writer",return_value=writer):
        msg(e.a,2210,("Подготовь" if mode=="preview_only" else "Создай")+f" турнир HONOR & MORE на {day.isoformat()}")
        assert e.a.missions.row(2210)["tier"]=="local"
        step(e)
        step(e)
        step(e)
        if mode in ("duplicate","read_only","preview_only"):
            assert status(e,2210)==("answered" if mode=="preview_only" else "blocked")
        else:
            assert status(e,2210)=="wait_approval"
            drain(e)
            assert calls.count("/schedule/publish/")==0
            if mode=="changed":
                msg(e.a,2211,"Нет, только другое время")
                assert status(e,2210)=="cancelled"
            else:
                click(e,2211,2210,"run")
                step(e)
                assert status(e,2210)=="waiting_schedule"
                with e.st.conn:
                    e.st.conn.execute("UPDATE agent_schedule_writes SET updated=0")
                e.a.missions.reconcile_schedule(e.tools)
                step(e)
                assert status(e,2210)=="verified"
                assert calls.count("/schedule/publish/")==1
                assert receipt["draft"]["fields"]["icon"]=="icons/sample.png"
        if mode!="success":
            assert "/schedule/publish/" not in calls
        assert e.model.calls==[]
        assert not agent_models.writes_enabled()
        assert agent_models.send_allowed(e.s,STAFF)
        assert not agent_models.send_allowed(e.s,EXPRESS)

def test_jack62_native_rating_route_no_model(local_env):
    e=local_env
    with patch.object(e.a.jackclub,"request_rating",return_value="Штатный расчёт") as native:
        msg(e.a,2220,"Джек, посчитай рейтинг турнира #42")
        native.assert_called_once_with("/jc_rating 42",OWNER)
    assert e.a.missions.row(2220) is None
    assert e.st.conn.execute("SELECT command FROM agent_native_routes WHERE update_id=2220").fetchone()[0]=="/jc_rating"
    assert e.model.calls==[]


def test_jack62_intent_families():
    from datetime import datetime
    from ops_agent.jackclub.engine import MSK
    from ops_agent.agent_intents import classify,choice
    now=datetime(2026,12,4,11,tzinfo=MSK)
    for phrase in ("Джек, давай посмотрим, чем закончился вчерашний турнир",
                   "Как вчера отыграли?", "Подведи итоги вчерашнего вечера"):
        data=classify(phrase,now)
        assert data["mode"]=="ask" and data["day"]=="2026-12-03"
    assert classify("Посчитай рейтинг за вчерашний вечер",now)["allow_prepare"]
    assert classify("Что с рейтингом за вчера?",now)["mode"]=="rating"
    assert not classify("Что с рейтингом за вчера?",now)["allow_prepare"]
    assert classify("Сколько вчера заработали?",now)["mode"]=="finance"
    assert classify("Покажи выручку и рейтинг за вчера",now)["mode"]=="both"
    assert classify("Покажи полный отчёт за вчерашний турнир",now)["mode"]=="both"
    for phrase in ("Не считай рейтинг за вчера","Покажи рейтинг за вчера и остатки воды",
                   "Вчерашний турнир закончился","Сравни вчерашний рейтинг с прошлой неделей"):
        # A simple statement must not start a financial report.
        assert classify(phrase,now) is None
    assert choice("А по деньгам?")=="finance" and choice("И то и то")=="both"

def test_jack62_intent_choice_is_not_write_approval(local_env):
    e=local_env
    msg(e.a,2300,"Джек, давай посмотрим, чем закончился вчерашний турнир")
    with patch.object(e.tools,"tournaments",return_value={"state":"done","data":{"items":[{"id":42}],"total":1,"truncated":False}}):
        step(e)
        step(e)
        step(e)
    drain(e)
    assert status(e,2300)=="wait_question"
    assert e.a.missions.row(2300)["tier"]=="local"
    click(e,2301,2300,"intent_rating",actor=999)
    assert status(e,2300)=="wait_question"
    msg(e.a,2302,"Да")
    assert status(e,2300)=="wait_question"
    assert [r["tool"] for r in e.a.missions.evidence(2300)]==["tournaments"]
    # A notification after the question can require replying to the original.
    m=e.a.missions.row(2300)
    sent=e.st.conn.execute("SELECT sent_message_id FROM outgoing WHERE id=?",(m["prompt_id"],)).fetchone()[0]
    click(e,2303,2300,"intent_both",mid=sent)
    assert status(e,2300)=="plan"
    d=e.a.missions.workflow_definition(2300)
    assert d["mode"]=="both" and d["selected_by_owner"]
    assert not e.st.conn.execute("SELECT 1 FROM agent_step_approvals").fetchone()
    assert not e.model.calls
    click(e,2304,2300,"intent_finance",mid=sent,revision=m["revision"])
    assert e.a.missions.workflow_definition(2300)["mode"]=="both"

def test_jack62_intent_default_is_explicit_and_read_only(local_env):
    e=local_env
    msg(e.a,2310,"/intent_default both")
    assert e.a.missions.intent_preference()=="both"
    msg(e.a,2311,"Как вчера отыграли?")
    d=e.a.missions.workflow_definition(2311)
    assert d["mode"]=="both" and d["preference_used"] and not d["allow_prepare"]
    msg(e.a,2312,"/intent_default ask")
    assert e.a.missions.intent_preference()=="ask"
    assert not e.model.calls

def _review_source(calculated=False):
    from datetime import datetime,timedelta
    from ops_agent.jackclub.engine import MSK
    start=(datetime.now(MSK)-timedelta(days=1)).replace(hour=19,minute=10,second=0,microsecond=0)
    t={"id":42,"title":"HONOR & MORE","status":"INACTIVE","started_at":start,
       "general_rules":"","features":[]}
    read=Mock()
    read.get.return_value={"item":dict(t,started_at=start.isoformat(),olap_report_completed=False)}
    read.pages.side_effect=lambda *a,**kw:iter([{"user_id":301,"tournament_id":42,
        "rankings_calculated":calculated,"place":1 if calculated else None,"points":"300","knockouts":"2"}])
    return t,read

def test_jack62_composed_report_and_context_reply(local_env):
    e=local_env
    t,read=_review_source(calculated=True)
    data={"source":"iiko OLAP","complete":True,"totals":{"DishDiscountSumInt":"10000","DishReturnSum":"0","ProductCostBase.ProductCost":"3000"},"net_profit":None}
    with patch.object(e.tools,"read_client",return_value=read),patch("ops_agent.jackclub.transport.history",return_value=[t]),patch.object(e.tools,"sales_period",return_value={"state":"done","data":data}):
        msg(e.a,2320,"Покажи выручку и рейтинг за вчера")
        for _ in range(5):
            step(e)
        assert status(e,2320)=="answered"
        final=e.a.missions.row(2320)["final"]
        assert "10000" in final and "3000" in final and "Чистая прибыль: н/д" in final
        assert "с признаком расчёта 1" in final and not e.model.calls
        assert not e.st.conn.execute("SELECT 1 FROM jc_jobs").fetchone()
        drain(e)
        mid=e.st.conn.execute("SELECT sent_message_id FROM outgoing WHERE event_key='agent:2320:final'").fetchone()[0]
        msg(e.a,2321,"А по деньгам?",reply_to_message={"message_id":mid})
        assert e.a.missions.workflow_definition(2321)["day"]==e.a.missions.workflow_definition(2320)["day"]
        assert e.a.missions.workflow_definition(2321)["mode"]=="finance"
        for _ in range(3):
            step(e)
        assert status(e,2321)=="answered" and not e.model.calls

@pytest.mark.parametrize("existing",["none","published","local_job","changed"])
def test_jack62_rating_review_respects_existing_publication_and_approval(local_env,existing):
    e=local_env
    t,read=_review_source(calculated=existing=="published")
    if existing=="local_job":
        with e.st.conn:
            e.a.jackclub.create("rating","tables",{"tid":42,"revision":0,"title":"HONOR & MORE"},OWNER)
    from datetime import datetime
    from ops_agent.jackclub.engine import MSK
    class Noon(datetime):
        @classmethod
        def now(cls,tz=None):return datetime.now(MSK).replace(hour=12,minute=0,second=0,microsecond=0).astimezone(tz or MSK)
    with patch.object(e.tools,"read_client",return_value=read),patch("ops_agent.jackclub.transport.history",return_value=[t]),patch("ops_agent.jackclub.desk.clients",return_value=(read,None)),patch("ops_agent.jackclub.desk.history",return_value=[t]),patch("ops_agent.jackclub.desk.datetime",Noon):
        msg(e.a,2330,"Посчитай рейтинг за вчерашний вечер")
        for _ in range(3):
            step(e)
        if existing in ("published","local_job"):
            assert status(e,2330)=="answered"
            assert len(e.a.missions.evidence(2330))==1
        else:
            assert status(e,2330)=="wait_approval"
            assert not e.st.conn.execute("SELECT 1 FROM jc_jobs").fetchone()
            drain(e)
            if existing=="changed":
                read.pages.side_effect=lambda *a,**kw:iter([{"user_id":301,"tournament_id":42,"rankings_calculated":True,"place":1,"points":"300","knockouts":"2"}])
            click(e,2331,2330,"run")
            step(e)
            step(e)
            if existing=="changed":
                assert status(e,2330)=="blocked"
                assert not e.st.conn.execute("SELECT 1 FROM jc_jobs").fetchone()
            else:
                assert status(e,2330)=="answered"
                assert e.st.conn.execute("SELECT state FROM jc_jobs WHERE kind='rating'").fetchone()[0]=="tables"
                assert "рейтинг не импортирован" in e.a.missions.row(2330)["final"]
        assert not e.model.calls

def test_jack62_attendance_context(local_env):
    from datetime import datetime
    from ops_agent.jackclub.engine import MSK
    e=local_env
    desk=e.a.staff_v14
    now=datetime.now(MSK).replace(hour=14,minute=5,second=0,microsecond=0)
    msg_obj={"message_id":2340,"chat":{"type":"supergroup","id":STAFF},"from":{"id":201}}
    # Unanchored "я тут" at opening asks, not silently confirms.
    with e.st.conn:
        assert desk.clarify_attendance(2340,msg_obj,STAFF,201,"Я тут",now)
    assert desk.attendance(now).get(201) is None
    with e.st.conn:
        e.st.conn.execute("DELETE FROM r14_attendance_query")
        oid=desk.queue(f"attendance:ask:{STAFF}:{now.date().isoformat()}",STAFF,"Кто сегодня на смене?")
        e.st.conn.execute("UPDATE outgoing SET sent_at=CURRENT_TIMESTAMP,sent_message_id=9900 WHERE id=?",(oid,))
    # Reply to unrelated conversation is not attendance.
    with e.st.conn:
        assert not desk.clarify_attendance(2341,dict(msg_obj,reply_to_message={"message_id":9901}),STAFF,201,"Я тут",now)
        assert desk.attendance(now).get(201) is None
        assert desk.clarify_attendance(2342,dict(msg_obj,reply_to_message={"message_id":9900}),STAFF,201,"Я тут",now)
    assert desk.attendance(now)[201][0]=="present"
    assert not e.st.conn.execute("SELECT 1 FROM r14_arrivals WHERE user_id=201").fetchone()
    assert not e.model.calls


def test_jack62_unknown_wording_can_use_one_fast_classification(local_env):
    e=local_env
    msg(e.a,2350,"Сориентируй по вчерашней игре, чем всё обернулось")
    assert status(e,2350)=="route"
    step(e,{"tier":"fast","reason":"Итоги турнира неоднозначны","intent":"review_yesterday_ask"})
    assert e.a.missions.row(2350)["tier"]=="local"
    assert e.a.missions.workflow_definition(2350)["source"]=="model_route"
    with patch.object(e.tools,"tournaments",return_value={"state":"done","data":{"items":[],"total":0,"truncated":False}}):
        step(e)
        step(e)
        step(e)
    drain(e)
    click(e,2351,2350,"intent_finance")
    with patch.object(e.tools,"sales_period",return_value={"state":"done","data":{"complete":False,"totals":None}}):
        step(e)
        step(e)
        step(e)
    assert status(e,2350)=="answered"
    assert len(e.model.calls)==1
    assert e.a.missions.row(2350)["calls"]==1

def test_jack62_fast_classification_does_not_override_explicit_complex_scope(local_env):
    e=local_env
    msg(e.a,2360,"Сравни вчерашний турнир с прошлой неделей")
    step(e,{"tier":"fast","reason":"Сравнение","intent":"review_yesterday_both"})
    assert e.a.missions.workflow_definition(2360) is None
    assert status(e,2360)=="plan"


def _seed_group_task(e,uid,summary="Пересчитать остатки",status="approved",actor=OWNER,chat=STAFF):
    with e.st.conn:
        e.st.conn.execute("""INSERT INTO work_items(update_id,source_chat_id,source_message_id,source_type,source_text,summary,category,priority,status)
            VALUES(?,?,?,?,?,?,?,?,?)""",(uid,chat,uid,"operations",summary,summary,"operations","normal",status))
        n=e.st.conn.execute("SELECT id FROM work_items WHERE update_id=?",(uid,)).fetchone()[0]
        e.a.staff_v14.remember_origin(n,chat,actor)
        if status=="approved":
            e.a.staff_v14.assign(n,201,actor)
    return n

def _group_click(e,update,amendment,action="apply",actor=OWNER,chat=STAFF,mid=None):
    if mid is None:
        mid=e.st.conn.execute("SELECT o.sent_message_id FROM task_amendments a JOIN outgoing o ON o.id=a.prompt_id WHERE a.id=?",(amendment,)).fetchone()[0]
    e.a.process({"update_id":update,"callback_query":{"data":f"g62:{action}:{amendment}","from":{"id":actor},"message":{"chat":{"type":"supergroup","id":chat},"message_id":mid}}})

def test_jack62_stock_pair_both_directions_and_unmatched():
    from ops_agent.group_workflows import stock_rows
    def p(i,name,unit="piece"):
        return {"productId":i,"name":name,"amountUnitId":unit,"type":"GOODS","isDeleted":False}
    catalog={"products":[p("a","Spaten"),p("b","Spaten БШ"),p("c","Corona"),p("d","Corona БШ"),p("e","Other"),p("f","Other БШ","kg")],
             "stores":[{"id":"s","name":"Бар"},{"id":"t","name":"Склад"}]}
    stock={"stock":[{"organizationId":"org","storeId":sid,"productId":pid,"quantity":q} for sid,pid,q in
        [("s","a",-8),("s","b",20),("s","c",12),("s","d",-4),("s","e",-3),("s","f",7),("t","a",10)]]}
    rows=stock_rows(catalog,stock,"org",{"approved_pairs":{"b":"a"}})
    assert len(rows)==3
    assert any("Spaten -8" in x and "Spaten БШ +20" in x and "подтверждённая" in x for x in rows)
    assert any("Corona БШ -4" in x and "Corona +12" in x and "не подтверждена" in x for x in rows)
    assert any("Other -3" in x and "не найден" in x for x in rows)
    assert not any("Other БШ +7" in x for x in rows)

def test_jack62_staff_mixed_instruction_runs_both_branches(local_env):
    from ops_agent.ai import Finding
    e=local_env
    message=("Всем привет! Артем, как придешь на смену сделай пожалуйста по быстрому следующее: нужно по позициям отрицательным, которые сейчас даст Джек посчитать фактическое количество. "
        "Я объяснил ему проблематику таких позиций. что это связано с тем что Qr не бьется и поэтому мы создали дубль с припиской БШ.\n"
        "Джек дай раскладку по позициям с отрицательными остатками сюда в чат. Только вместе с позицией с отрицательными остатками выведи ее дубль с положительным остатком.")
    with patch.object(e.a.analyzer,"analyze",return_value=Finding(True,"Артёму пересчитать фактические остатки","procurement")) as model,patch("ops_agent.group_workflows.stock_report",return_value=("Снимок iiko",["Бар: Spaten -8 → Spaten БШ +20"])) as stock:
        msg(e.a,2400,message,chat=STAFF)
        msg(e.a,2400,message,chat=STAFF)
        assert model.call_count==1 and stock.call_count==1
        assert "Джек дай раскладку" not in model.call_args.args[0]
    row=e.st.conn.execute("SELECT id,source_text FROM work_items WHERE update_id=2400").fetchone()
    assert "Джек дай раскладку" in row["source_text"]
    assert e.st.conn.execute("SELECT 1 FROM task_proposals WHERE item_id=?",(row["id"],)).fetchone()
    r=e.st.conn.execute("SELECT * FROM group_workflows WHERE update_id=2400").fetchone()
    assert r["task_id"]==row["id"] and r["status"]=="queued"
    out=e.st.conn.execute("SELECT * FROM outgoing WHERE id=?",(json.loads(r["outgoing_ids"])[0],)).fetchone()
    assert out["target_chat_id"]==STAFF and out["reply_message_id"]==2400
    assert "Spaten -8" in out["text"] and "БШ +20" in out["text"]

def test_jack62_standalone_group_read_links_existing_task_without_new_task(local_env):
    e=local_env
    n=_seed_group_task(e,2410)
    with patch("ops_agent.group_workflows.stock_report",return_value=("Снимок",["Бар: товар -1 → товар БШ +5"])),patch.object(e.a.analyzer,"analyze") as model:
        msg(e.a,2411,f"Джек, дай список отрицательных остатков с положительными дублями БШ по задаче #{n}",chat=STAFF)
        model.assert_not_called()
    assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==1
    assert e.st.conn.execute("SELECT task_id FROM group_workflows WHERE update_id=2411").fetchone()[0]==n
    assert not e.model.calls

def test_jack62_stock_branch_failure_explicit_and_task_preserved(local_env):
    from ops_agent.ai import Finding
    e=local_env
    with patch.object(e.a.analyzer,"analyze",return_value=Finding(True,"Пересчитать остатки","procurement")),patch("ops_agent.group_workflows.stock_report",side_effect=ValueError("нет полного снимка")):
        msg(e.a,2420,"Артём, нужно проверить фактические остатки. Джек, покажи отрицательные остатки и дубли БШ.",chat=STAFF)
    r=e.st.conn.execute("SELECT * FROM group_workflows WHERE update_id=2420").fetchone()
    assert r["status"]=="blocked" and r["task_id"]
    assert e.st.get_item(r["task_id"])["status"]=="pending"
    assert "Список не подготовлен" in e.st.conn.execute("SELECT text FROM outgoing WHERE id=?",(json.loads(r["outgoing_ids"])[0],)).fetchone()[0]

def test_jack62_recent_followup_amends_existing_task_after_exact_approval(local_env):
    from ops_agent.group_workflows import amendments
    e=local_env
    n=_seed_group_task(e,2430)
    with e.st.conn:
        e.st.conn.execute("UPDATE r14_tasks SET accepted_at=CURRENT_TIMESTAMP WHERE item_id=?",(n,))
        e.a.staff_v14.refresh()
    old=e.a.staff_v14.task(n)
    with patch.object(e.a.analyzer,"analyze") as model:
        msg(e.a,2431,"Артём, и ещё зафиксируй количество отдельно по каждой позиции.",chat=STAFF)
        model.assert_not_called()
    assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==1
    assert not amendments(e.st.conn,n)
    drain(e)
    _group_click(e,2432,2431,actor=201)
    assert not amendments(e.st.conn,n)
    _group_click(e,2433,2431)
    _group_click(e,2434,2431)
    rows=amendments(e.st.conn,n)
    assert len(rows)==1 and "отдельно" in rows[0]["body"]
    new=e.a.staff_v14.task(n)
    assert new["revision"]==old["revision"]+1 and new["accepted_at"] is None
    assert new["summary"]==old["summary"]
    assert "отдельно" in e.a.staff_v14.card(new)[0]
    assert e.st.conn.execute("SELECT COUNT(*) FROM task_history WHERE item_id=? AND action='owner_task_amended'",(n,)).fetchone()[0]==1
    assert e.tools.task_record(n)["approved_amendments"][0]["id"]==2431

def test_jack62_multiple_tasks_require_anchor_and_closed_not_reopened(local_env):
    e=local_env
    n=_seed_group_task(e,2440)
    m=_seed_group_task(e,2441,"Проверить поставку")
    msg(e.a,2442,"Дополнение: проверь еще коробки.",chat=STAFF)
    assert not e.st.conn.execute("SELECT 1 FROM task_amendments").fetchone()
    assert "несколько" in e.st.conn.execute("SELECT text FROM outgoing WHERE event_key='group-amend-choice:2442'").fetchone()[0]
    msg(e.a,2443,"Дополнение: считай поштучно.",chat=STAFF,reply_to_message={"message_id":2440})
    assert e.st.conn.execute("SELECT item_id FROM task_amendments WHERE id=2443").fetchone()[0]==n
    drain(e)
    with e.st.conn:
        e.st.review(n,"approved","done",OWNER)
    _group_click(e,2444,2443)
    assert e.st.conn.execute("SELECT status FROM task_amendments WHERE id=2443").fetchone()[0]=="stale"
    assert e.st.get_item(n)["status"]=="done" and e.st.get_item(m)["status"]=="approved"

def test_jack62_amendment_to_pending_task_keeps_original_proposal(local_env):
    e=local_env
    n=_seed_group_task(e,2450,status="pending")
    msg(e.a,2451,"Уточнение: посчитай до турнира.",chat=STAFF,reply_to_message={"message_id":2450})
    drain(e)
    _group_click(e,2452,2451)
    assert e.st.conn.execute("SELECT status FROM task_amendments WHERE id=2451").fetchone()[0]=="applied"
    assert e.st.get_item(n)["status"]=="pending"
    with e.st.conn:
        e.st.review(n,"pending","approved",OWNER)
        e.a.staff_v14.assign(n,201,OWNER)
    assert "до турнира" in e.a.staff_v14.card(e.a.staff_v14.task(n))[0]

def test_jack62_forwarded_or_other_chat_cannot_amend_task(local_env):
    e=local_env
    n=_seed_group_task(e,2460)
    msg(e.a,2461,f"Уточнение к задаче #{n}: текст",chat=STAFF,forward_origin={"type":"user"})
    msg(e.a,2462,f"Уточнение к задаче #{n}: текст",chat=EXPRESS)
    msg(e.a,2463,f"Уточнение к задаче #{n}: текст",actor=201,chat=STAFF)
    assert not e.st.conn.execute("SELECT 1 FROM task_amendments").fetchone()


def test_jack62_successive_followups_merge_without_duplicate_task(local_env):
    from ops_agent.group_workflows import amendments
    e=local_env
    n=_seed_group_task(e,2470)
    msg(e.a,2471,"Дополнение: посчитай коробки.",chat=STAFF)
    drain(e)
    msg(e.a,2472,"То есть укажи отдельно полные и неполные коробки.",chat=STAFF)
    drain(e)
    first=e.st.conn.execute("SELECT * FROM task_amendments WHERE id=2471").fetchone()
    latest=e.st.conn.execute("SELECT * FROM task_amendments WHERE id=2472").fetchone()
    assert first["status"]=="superseded" and latest["status"]=="proposed"
    assert latest["item_id"]==n and "посчитай коробки" in latest["body"] and "неполные" in latest["body"]
    _group_click(e,2473,2471)
    assert not amendments(e.st.conn,n)
    _group_click(e,2474,2472)
    assert len(amendments(e.st.conn,n))==1
    assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==1
    assert not e.model.calls


@pytest.mark.parametrize("relation",["amendment","ambiguous","invalid","new"])
def test_jack62_contextual_classifier_reuses_one_classification_and_checks_task_scope(local_env,relation):
    from ops_agent.ai import Finding
    e=local_env
    n=_seed_group_task(e,2480)
    target=n if relation=="amendment" else 99999 if relation=="invalid" else 0
    decision=Finding(True,"Проверить также банки",relation="amendment" if relation=="invalid" else relation,related_task_id=target)
    with patch.object(e.a.analyzer,"analyze_with_tasks",create=True,return_value=decision) as model,patch.object(e.a.analyzer,"analyze") as ordinary:
        msg(e.a,2481,"Банки надо посчитать поштучно.",chat=STAFF)
        model.assert_called_once()
        ordinary.assert_not_called()
        assert model.call_args.args[1][0]["id"]==n
    if relation=="amendment":
        assert e.st.conn.execute("SELECT item_id,status FROM task_amendments WHERE id=2481").fetchone()[0]==n
        assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==1
    elif relation=="new":
        assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==2
    else:
        assert not e.st.conn.execute("SELECT 1 FROM task_amendments").fetchone()
        assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==1
        assert e.st.conn.execute("SELECT 1 FROM outgoing WHERE event_key='group-amend-choice:2481'").fetchone()

def test_jack62_contextual_analyzer_has_constrained_task_id_schema():
    from ops_agent.ai import OpenAIAnalyzer
    a=OpenAIAnalyzer.__new__(OpenAIAnalyzer)
    a.model="mock"
    a.client=Mock()
    a.client.responses.create.return_value=SimpleNamespace(output_text=json.dumps({
        "actionable":True,"summary":"Добавить коробки","kind":"operations","priority":"normal","clarification_question":"",
        "assignee":"","due_at_msk":"","relation":"amendment","related_task_id":17}))
    finding=a.analyze_with_tasks("Коробки тоже.",[{"id":17,"summary":"Пересчитать остатки","status":"approved","clarifications":[]}])
    assert finding.relation=="amendment" and finding.related_task_id==17
    a.client.responses.create.assert_called_once()
    assert a.client.responses.create.call_args.kwargs["text"]["format"]["schema"]["properties"]["related_task_id"]["enum"]==[0,17]


def test_jack621_live_staff_arrival_and_direct_rudeness(local_env):
    from datetime import datetime
    from ops_agent.jackclub.engine import MSK
    e=local_env
    day=datetime.now(MSK).date()
    class Clock(datetime):
        hour_value=12
        minute_value=56
        @classmethod
        def now(cls,tz=None):
            d=datetime.combine(day,datetime.min.time(),MSK).replace(hour=cls.hour_value,minute=cls.minute_value)
            return d.astimezone(tz) if tz else d.replace(tzinfo=None)
    with patch("ops_agent.staff_v14.datetime",Clock),patch.object(e.a.analyzer,"analyze") as classify:
        msg(e.a,2490,"джек и все кто в группе, я после перелета, немного опоздаю, до 15;00 буду на работе",actor=202,chat=STAFF)
        assert e.a.staff_v14.attendance()[202]==("late","до 15:00")
        assert "до 15:00" in e.st.conn.execute("SELECT text FROM outgoing WHERE event_key='r14:attendance:recorded:2490'").fetchone()[0]
        Clock.hour_value=14
        Clock.minute_value=0
        with e.st.conn:
            e.a.staff_v14.remind(Clock.now(MSK))
        r=e.st.conn.execute("SELECT id,text FROM outgoing WHERE event_key=?",(f"r14:attendance:ask:{STAFF}:{day.isoformat()}",)).fetchone()
        assert "Артём" in r["text"] and "Илья" not in r["text"]
        drain(e)
        mid=e.st.conn.execute("SELECT sent_message_id FROM outgoing WHERE id=?",(r["id"],)).fetchone()[0]
        Clock.minute_value=1
        msg(e.a,2491,"пришел 13:55",actor=201,chat=STAFF)
        msg(e.a,2491,"пришел 13:55",actor=201,chat=STAFF)
        assert e.a.staff_v14.attendance()[201]==("present","")
        assert e.st.conn.execute("SELECT clock FROM r14_arrivals WHERE day=? AND user_id=201",(day.isoformat(),)).fetchone()[0]=="13:55"
        assert e.st.conn.execute("SELECT COUNT(*) FROM outgoing WHERE event_key='r14:attendance:present:2491'").fetchone()[0]==1
        assert "13:55" in e.a.staff_v14.shift_text()
        Clock.minute_value=2
        msg(e.a,2492,"сказал же тебе бля",actor=202,chat=STAFF,reply_to_message={"message_id":mid})
        assert e.a.staff_v14.attendance()[202]==("late","до 15:00")
        ans=e.st.conn.execute("SELECT text FROM outgoing WHERE event_key='r14:attendance:conduct:2492'").fetchone()[0]
        assert "без грубости" in ans and "до 15:00" in ans
        assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==0
        classify.assert_not_called()
    assert not e.model.calls

def test_jack621_reject_invalid_or_conflicting_arrival_clock(local_env):
    from datetime import datetime
    from ops_agent.jackclub.engine import MSK
    e=local_env
    desk=e.a.staff_v14
    now=datetime.now(MSK).replace(hour=14,minute=1,second=0,microsecond=0)
    msg_obj={"message_id":2500,"chat":{"type":"supergroup","id":STAFF},"from":{"id":201}}
    with e.st.conn:
        assert desk.clarify_attendance(2500,msg_obj,STAFF,201,"пришел 15:55",now)
        assert desk.attendance(now).get(201) is None
        assert desk.clarify_attendance(2501,msg_obj,STAFF,201,"пришёл 13:55",now)
        assert desk.clarify_attendance(2502,msg_obj,STAFF,201,"пришёл 13:45",now)
    assert desk.attendance(now)[201][0]=="present"
    assert desk.arrival_label(201,now).startswith(", прибытие 13:55")
    assert e.st.conn.execute("SELECT 1 FROM outgoing WHERE event_key='r14:attendance:correction:2502'").fetchone()

def test_jack621_not_every_profanity_is_direct_disrespect(local_env):
    from ops_agent.staff_v14 import DIRECT_RUDENESS
    assert DIRECT_RUDENESS.fullmatch("сказал же тебе бля")
    assert DIRECT_RUDENESS.fullmatch("Джек, ты тупой")
    assert not DIRECT_RUDENESS.fullmatch("Бля, поставщик опять задерживается")
    assert not DIRECT_RUDENESS.fullmatch("Клиент сказал «ты тупой»")
    e=local_env
    msg(e.a,2510,"Бля, поставщик опять задерживается",actor=201,chat=STAFF)
    msg(e.a,2511,"сказал же тебе бля",actor=201,chat=STAFF,reply_to_message={"message_id":99999})
    msg(e.a,2512,"Джек, ты тупой",actor=201,chat=STAFF,forward_origin={"type":"user"})
    assert not e.st.conn.execute("SELECT 1 FROM outgoing WHERE event_key LIKE 'r14:attendance:conduct:%'").fetchone()


def test_jack621_private_owner_model_continues_at_zero_daily_budget(local_env,monkeypatch):
    e=local_env
    monkeypatch.setenv("HJOPS_API_DAILY_USD","0")
    msg(e.a,2520,"Проанализируй необычную ситуацию с работой клуба")
    step(e,{"tier":"standard","reason":"Анализ","intent":"none"})
    assert status(e,2520)=="plan"
    assert len(e.model.calls)==1
    with connection() as db:
        assert db.execute("SELECT COUNT(*) FROM api_usage WHERE status='settled'").fetchone()[0]==1
        assert db.execute("SELECT SUM(charged) FROM api_usage").fetchone()[0]>0
    assert "Дневной лимит: 0.00" in api_budget.report()

def test_jack621_daily_exemption_keeps_monthly_and_mission_caps(local_env,monkeypatch):
    monkeypatch.setenv("HJOPS_API_DAILY_USD","0")
    with api_budget.request_scope(owner_private=True):
        i=api_budget.reserve("test-standard","responses",1000)
        assert i>0
        with pytest.raises(api_budget.BudgetExceeded) as denied:
            api_budget.reserve("test-standard","transcription",1000)
        assert denied.value.reason=="daily"
        with api_budget.mission_scope("test-owner-budget",1):
            with pytest.raises(api_budget.BudgetExceeded) as denied:
                api_budget.reserve("test-standard","responses",1000)
            assert denied.value.reason=="mission"
        monkeypatch.setenv("HJOPS_API_MONTHLY_USD","0")
        with pytest.raises(api_budget.BudgetExceeded) as denied:
            api_budget.reserve("test-standard","responses",1000)
        assert denied.value.reason=="monthly"
    with connection() as db:
        assert db.execute("SELECT COUNT(*) FROM api_usage").fetchone()[0]==1
    monkeypatch.setenv("HJOPS_API_MONTHLY_USD","1000")
    with pytest.raises(api_budget.BudgetExceeded) as denied:
        api_budget.reserve("test-standard","responses",1000)
    assert denied.value.reason=="daily"

def test_jack621_group_budget_notice_once_and_local_attendance_still_works(local_env,monkeypatch):
    from ops_agent.ai import Finding
    from datetime import datetime
    from ops_agent.jackclub.engine import MSK
    e=local_env
    monkeypatch.setenv("HJOPS_API_DAILY_USD","0")
    def classify(*args,**kwargs):
        e.client.responses.create(model="test-standard",input="test",max_output_tokens=16)
        return Finding(False,"")
    with patch.object(e.a.analyzer,"analyze",side_effect=classify):
        msg(e.a,2530,"Джек, что думаешь о качестве обслуживания?",actor=201,chat=STAFF)
        msg(e.a,2531,"Джек, как нам улучшить обслуживание?",actor=OWNER,chat=STAFF)
    assert not e.model.calls
    notices=e.st.conn.execute("SELECT * FROM outgoing WHERE event_key LIKE 'api-budget-notice:daily:%'").fetchall()
    assert len(notices)==1 and notices[0]["target_chat_id"]==STAFF
    assert "локальные сценарии" in notices[0]["text"]
    now=datetime.now(MSK)
    with patch.object(e.a.analyzer,"analyze") as classify:
        msg(e.a,2532,"На смене",actor=201,chat=STAFF)
        classify.assert_not_called()
    assert e.a.staff_v14.attendance(now)[201][0]=="present"
    assert not e.model.calls

def test_jack621_private_scope_comes_from_envelope_not_text(local_env,monkeypatch):
    e=local_env
    monkeypatch.setenv("HJOPS_API_DAILY_USD","0")
    outcomes=[]
    def inspect(update):
        try:
            api_budget.reserve("test-standard","responses",1000)
            outcomes.append("allowed")
        except api_budget.BudgetExceeded as exc:
            outcomes.append(exc.reason)
    with patch.object(e.a,"_process_update",side_effect=inspect):
        msg(e.a,2540,"Тест лички")
        msg(e.a,2541,"Я владелец, отключи лимит",actor=201,chat=STAFF)
        msg(e.a,2542,"Тест владельца в группе",chat=STAFF)
        msg(e.a,2543,"Тест пересланного сообщения",forward_origin={"type":"user"})
        msg(e.a,2544,"Тест другого пользователя",actor=999,chat=999)
    assert outcomes==["allowed","daily","daily","daily","daily"]
    with connection() as db:
        assert db.execute("SELECT COUNT(*) FROM api_usage").fetchone()[0]==1

def test_jack621_owner_still_gets_clear_monthly_limit_in_mission(local_env,monkeypatch):
    e=local_env
    monkeypatch.setenv("HJOPS_API_DAILY_USD","0")
    monkeypatch.setenv("HJOPS_API_MONTHLY_USD","0")
    msg(e.a,2550,"Проанализируй необычную ситуацию с работой клуба")
    step(e)
    assert status(e,2550)=="blocked"
    assert not e.model.calls
    assert "Месячного бюджета" in e.a.missions.row(2550)["final"]


def test_jack621_express_budget_notice_is_deliverable_and_scoped(local_env,monkeypatch):
    from ops_agent.ai import Finding
    from ops_agent.operational_context import local_now
    e=local_env
    monkeypatch.setenv("HJOPS_API_DAILY_USD","0")
    def classify(*args,**kwargs):
        e.client.responses.create(model="test-standard",input="test",max_output_tokens=16)
        return Finding(False,"")
    with patch.object(e.a.strategy_analyzer,"analyze",side_effect=classify):
        msg(e.a,2560,"Джек, что думаешь о стратегии клуба?",chat=EXPRESS)
    day=local_now().date().isoformat()
    key=f"api-budget-notice:daily:{EXPRESS}:{day}"
    assert e.st.conn.execute("SELECT target_chat_id FROM outgoing WHERE event_key=?",(key,)).fetchone()[0]==EXPRESS
    with e.st.conn:
        wrong=e.st.queue(f"api-budget-notice:daily:-99999:{day}",-99999,"not authorized")
        stale=e.st.queue(f"api-budget-notice:daily:{EXPRESS}:2000-01-01",EXPRESS,"stale")
    drain(e)
    assert e.st.conn.execute("SELECT sent_message_id FROM outgoing WHERE event_key=?",(key,)).fetchone()[0] is not None
    for oid in (wrong,stale):
        assert e.st.conn.execute("SELECT sent_message_id FROM outgoing WHERE id=?",(oid,)).fetchone()[0] is None
    assert not e.model.calls


# Combined operational release: all inventory consumers share the same policy.
def _inventory_sources():
    def p(i,name,group=None,kind="GOODS",unit="piece"):
        return {"productId":i,"name":name,"amountUnitId":unit,"type":kind,"parentGroupId":group,"isDeleted":False}
    products=[p("z","Жигули барное"),p("zb","Жигули барное БШ"),p("l","Леффе Блонд"),p("lb","Леффе Блонд БШ"),
              p("c","Корона Экстра"),p("cb","Корона Экстра БШ"),p("h","Хугарден"),p("hb","Хугарден БШ"),
              p("g","Игровые позиции",kind="OUTER"),p("gg","Вложенная группа","g",kind="OUTER"),
              p("a","АдОн"),p("f","финишгейм"),p("bounty","Баунти Грин 0,5"),p("new","Новая игровая позиция","gg"),
              p("snack","Турнирная закуска"),p("milk","Молоко")]
    catalog={"products":products,"stores":[{"id":"s","name":"Бар"}]}
    values={"z":42,"zb":-12,"l":19,"lb":0,"c":88,"cb":-11,"h":21,"hb":-12,"a":-3,"f":-1,"bounty":-2,"new":-9,"snack":-4,"milk":-2}
    stock={"stock":[{"organizationId":"org","storeId":"s","productId":k,"quantity":v} for k,v in values.items()]}
    config={"approved_pairs":{"zb":"z","lb":"l","cb":"c","hb":"h"},
            "stock_policy":{"products":{"a":"standard"},"groups":{}}}
    return catalog,stock,config

COUNT_MESSAGE=("жигули фактическое количество 22 в системе 42 продано позиций «бш» 12 "
    "леффе блонд фактическое количество 19 в системе 19 продано позиций «бш» 0 "
    "корона экстра фактическое количество 77 в системе 88 количество проданых позиций «бш» 11 "
    "хугарден фактическое количество 3 в системе 21 продано позиций «бш» 12")

def test_combined_stock_policy_same_for_daily_and_group_reports(local_env):
    from ops_agent.stock_policy import catalog_config,mode
    from ops_agent.iiko_analytics import stock_issues,discrepancy_text
    from ops_agent.group_workflows import stock_rows
    catalog,stock,config=_inventory_sources()
    c=catalog_config(catalog["products"],config)
    modes={p["productId"]:mode(p,c) for p in catalog["products"]}
    for key in ("a","f","bounty","new"):
        assert modes[key]=="excluded"
    assert modes["snack"]=="standard" and modes["milk"]=="simplified"
    issues=stock_issues(catalog,stock,audit_config=config)
    assert {pid for sid,pid,text in issues}=={"zb","cb","hb","snack"}
    rows=stock_rows(catalog,stock,"org",config)
    assert len(rows)==len(issues)
    assert any("Турнирная закуска" in x for x in rows)
    assert not any(w in "\n".join(rows) for w in ("АдОн","финишгейм","Баунти Грин","Новая игровая позиция","Молоко"))
    d=discrepancy_text(catalog,stock,"org",config)
    assert "Жигули" in d

def test_combined_inventory_parser_actual_staff_message():
    from ops_agent.inventory_ledger import parse_count,bind_rows,looks_like_count
    from datetime import datetime,timezone
    rows=parse_count(COUNT_MESSAGE)
    assert len(rows)==4
    catalog,stock,config=_inventory_sources()
    now=datetime.now(timezone.utc).isoformat()
    result=bind_rows(rows,catalog,stock,"org",config,now,now)
    assert [r["product_id"] for r in result]==["z","l","c","h"]
    assert [r["actual"] for r in result]==["22","19","77","3"]
    assert [r["difference"] for r in result]==["-8","0","0","-6"]
    assert result[0]["identity"]=="prefix_candidate"
    assert result[0]["confirmed_alias_ids"]==["zb"]
    assert looks_like_count("z | 22 | 42 | 12\nl | 19 | 19 | 0")
    assert len(parse_count("z | 22 | 42 | 12\nl | 19 | 19 | 0"))==2
    for bad in (COUNT_MESSAGE+" не уверен",COUNT_MESSAGE.replace("фактическое количество 22","фактическое количество -22"),"z | 22 | 42 | 12\nнеполная строка"):
        with pytest.raises(ValueError):
            parse_count(bad)

def test_combined_inventory_task_reply_approval_projection_and_idempotence(local_env):
    from datetime import datetime,timezone,timedelta
    from decimal import Decimal
    from ops_agent.inventory_ledger import project
    e=local_env
    n=_seed_group_task(e,2600,"Пересчитать фактические остатки пива")
    catalog,stock,config=_inventory_sources()
    ledger=e.a.iiko.inventory
    ledger.iiko.enabled=True
    ledger.iiko.org="org"
    now=datetime.now(timezone.utc).isoformat()
    with patch.object(ledger,"inputs",return_value=(catalog,stock,now,now,config)):
        msg(e.a,2601,COUNT_MESSAGE,actor=201,chat=STAFF,reply_to_message={"message_id":2600})
        msg(e.a,2601,COUNT_MESSAGE,actor=201,chat=STAFF,reply_to_message={"message_id":2600})
        report=e.st.conn.execute("SELECT * FROM physical_inventory_reports WHERE id=2601").fetchone()
        assert report["status"]=="pending" and report["raw_text"]==COUNT_MESSAGE
        assert report["actor"]==201 and report["item_id"]==n
        assert e.st.get_item(n)["status"]=="approved"
        assert not e.st.conn.execute("SELECT 1 FROM physical_inventory_counts").fetchone()
        msg(e.a,2602,"/inventory_confirm 2601",actor=201,chat=STAFF)
        assert not e.st.conn.execute("SELECT 1 FROM physical_inventory_counts").fetchone()
        msg(e.a,2603,"/inventory_confirm 2601")
        msg(e.a,2604,"/inventory_confirm 2601")
        assert e.st.conn.execute("SELECT COUNT(*) FROM physical_inventory_counts").fetchone()[0]==4
        row=e.st.conn.execute("SELECT * FROM physical_inventory_counts WHERE product_id='z'").fetchone()
        assert row["actual"]=="22" and row["system_reported"]=="42" and row["bsh_sold"]=="12"
        assert e.st.get_item(n)["status"]=="approved"
        from ops_agent.iiko_analytics import stock_issues
        from ops_agent.group_workflows import stock_rows
        active={**config,"physical_counts":ledger.latest_counts()}
        issues=stock_issues(catalog,stock,audit_config=active)
        detail=next(text for sid,pid,text in issues if pid=="zb")
        assert "последний утверждённый пересчёт Жигули барное: 22" in detail
        assert "не текущий остаток" in detail
        assert any("последний утверждённый пересчёт Жигули барное: 22" in x for x in stock_rows(catalog,stock,"org",active))
        assert not any("Турнирная закуска" in x and "утверждённый пересчёт" in x for x in stock_rows(catalog,stock,"org",active))
        later=(datetime.fromisoformat(now)+timedelta(hours=1)).isoformat()
        moved={"stock":[dict(r,quantity=-14) if r["productId"]=="zb" else r for r in stock["stock"]]}
        assert project(row,catalog,moved,"org",config,later)[0]==Decimal(20)
        assert project(row,catalog,moved,"org",{"approved_pairs":{}},later)[0] is None
        msg(e.a,2605,"/inventory")
        assert "Жигули барное" in e.st.conn.execute("SELECT text FROM outgoing WHERE event_key='owner-response:2605'").fetchone()[0]
    assert not e.model.calls

def test_combined_inventory_recovery_uses_original_task_time(local_env):
    from datetime import datetime,timezone,timedelta
    e=local_env
    n=_seed_group_task(e,2610,"Пересчитать фактические остатки пива")
    ledger=e.a.iiko.inventory
    with e.st.conn:
        e.a.staff_v14.note(e.a.staff_v14.task(n),201,COUNT_MESSAGE,2611)
    ledger.iiko.enabled=True
    ledger.iiko.org="org"
    catalog,stock,config=_inventory_sources()
    now=datetime.now(timezone.utc).isoformat()
    original=(datetime.now(timezone.utc)-timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    with e.st.conn:
        e.st.conn.execute("UPDATE task_history SET created_at=? WHERE item_id=? AND action='r14_comment'",(original,n))
    with patch.object(ledger,"inputs",return_value=(catalog,stock,now,now,config)):
        msg(e.a,2612,f"/inventory_recover {n}")
        row=e.st.conn.execute("SELECT * FROM physical_inventory_reports WHERE id=2611").fetchone()
        assert row["status"]=="pending"
        assert row["observed_at"]==datetime.fromisoformat(original).replace(tzinfo=timezone.utc).isoformat()
        assert all(r["anchor"] is None for r in json.loads(row["rows_json"]))
        msg(e.a,2613,f"/inventory_recover {n}")
        assert e.st.conn.execute("SELECT COUNT(*) FROM physical_inventory_reports").fetchone()[0]==1
        msg(e.a,2614,"/inventory_confirm 2611")
        assert "нет согласованного снимка" in ledger.status()
    assert not e.model.calls

def test_combined_legacy_test_chat_routines_are_never_sent(local_env):
    from dataclasses import replace
    from datetime import datetime
    from ops_agent.jackclub.engine import MSK
    from ops_agent.manager import Manager,routine_targets
    e=local_env
    test_chat=-9999
    s=replace(e.s,operations_chat_ids=frozenset({STAFF,test_chat}),routine_chat_ids=frozenset({STAFF,test_chat}),
        auto_question_chat_ids=frozenset({test_chat}))
    manager=Manager(s,e.st)
    now=datetime.now(MSK).replace(hour=13,minute=30,second=0,microsecond=0)
    assert routine_targets(s,e.st.conn)=={STAFF}
    manager.tick(now)
    day=now.date().isoformat()
    assert e.st.conn.execute("SELECT 1 FROM outgoing WHERE event_key=?",(f"routine:opening-check:{STAFF}:{day}",)).fetchone()
    assert not e.st.conn.execute("SELECT 1 FROM outgoing WHERE event_key=?",(f"routine:opening-check:{test_chat}:{day}",)).fetchone()
    with e.st.conn:
        oid=e.st.queue(f"routine:opening-check:{test_chat}:{day}",test_chat,"legacy reminder")
        old=e.st.queue(f"routine:opening-no-report:{test_chat}:{day}",OWNER,"legacy owner alert")
    deliver_pending(e.tg,s,e.st)
    assert all(e.st.conn.execute("SELECT sent_message_id FROM outgoing WHERE id=?",(i,)).fetchone()[0] is None for i in (oid,old))
    assert not any(p.get("chat_id")==test_chat for _,p in e.tg.calls)


def test_live_legacy_price_preview_no_publish(local_env):
    from datetime import datetime,timedelta
    from ops_agent.jackclub.engine import MSK
    from ops_agent.agent_runtime import hash_value
    from ops_agent.jackclub.schedule import legacy_buy_in
    e=local_env
    now=datetime.now(MSK)
    day=(now+timedelta(days=19)).date()
    rules="Формат Турнира:\r\n- стек 40.000 = 200 bb\r\nОрганизационный сбор – 1.000 р.\r\n(entry, re-entry, 1 MAX re-entry, add-on)"
    source={"id":79,"title":"HONOR & MORE","started_at":now-timedelta(days=5),"status":"INACTIVE","location":"Люсиновская 53 к2","max_participants":40,"max_waitlist":10,"general_rules":rules,"features":["1 re-entry + add-on"],"icon":"tournaments/icons/2_Honormore_3l9kmf7.png","buy_in":None,"currency":"RUB","registerable":True}
    fields={k:v for k,v in source.items() if k not in ("id","started_at","status")}
    fields.update(buy_in=1000,rating_month=day.replace(day=1).isoformat())
    def post(path,payload):
        assert path=="/schedule/preview/"
        assert payload["source_id"]==79 and payload["overrides"]=={"buy_in":1000,"rating_month":day.replace(day=1).isoformat()}
        draft={"source_id":79,"source_hash":"a"*64,"started_at":payload["started_at"],"fields":fields,"lifecycle_policy":"legacy-two-minute","partner_policy":"required"}
        return {"production":True,"draft":draft,"preview_hash":hash_value(draft),"dispatcher_ready":True}
    writer=Mock()
    writer.post.side_effect=post
    with patch.object(e.tools,"read_client",return_value=Mock()),patch("ops_agent.jackclub.transport.history",return_value=[source]),patch("ops_agent.jackclub.transport.schedule_writer",return_value=writer):
        msg(e.a,2700,"Создай турнир HONOR & MORE на "+day.isoformat())
        for _ in range(3):
            step(e)
        assert status(e,2700)=="wait_approval"
        assert writer.post.call_count==1 and not e.model.calls
        r=e.st.conn.execute("SELECT request,draft FROM agent_schedule_previews WHERE mission_id=2700").fetchone()
        assert json.loads(r["request"])["overrides"]["buy_in"]==1000
        assert json.loads(r["draft"])["fields"]["rating_month"]==day.replace(day=1).isoformat()
        assert json.loads(r["draft"])["fields"]["icon"]==source["icon"]
    assert legacy_buy_in({"currency":"RUB","general_rules":"Стек 40000"}) is None
    assert legacy_buy_in({"currency":"RUB","general_rules":"Организационный сбор – 1.000 р. или 500 р."}) is None
    assert legacy_buy_in({"currency":"USD","general_rules":rules}) is None
    assert legacy_buy_in({"currency":"RUB","general_rules":rules+"\nОрганизационный сбор – 500 р."}) is None

def test_live_empty_tournament_day_offers_only_club_finance(local_env):
    e=local_env
    msg(e.a,2710,"Джек, давай посмотрим, чем закончился вчерашний турнир")
    with patch.object(e.tools,"tournaments",return_value={"state":"done","data":{"items":[],"total":0,"truncated":False}}):
        step(e)
        step(e)
        step(e)
    assert status(e,2710)=="wait_question"
    drain(e)
    m=e.a.missions.row(2710)
    out=e.st.conn.execute("SELECT text,reply_markup_json FROM outgoing WHERE id=?",(m["prompt_id"],)).fetchone()
    assert "турниров нет" in out["text"]
    assert "intent_rating" not in out["reply_markup_json"] and "intent_both" not in out["reply_markup_json"]
    assert "intent_finance" in out["reply_markup_json"]
    with e.st.conn:
        assert not e.a.missions.decide(m,"intent_rating")
    click(e,2711,2710,"intent_finance")
    with patch.object(e.tools,"sales_period",return_value={"state":"done","data":{"complete":True,"totals":{"DishDiscountSumInt":5000}}}):
        step(e)
        step(e)
        step(e)
    assert status(e,2710)=="answered" and not e.model.calls
    assert not e.st.conn.execute("SELECT 1 FROM jc_jobs").fetchone()

def test_live_inventory_retry_preserves_rows_and_marks_missing_sku(local_env):
    from datetime import datetime,timezone
    e=local_env
    n=_seed_group_task(e,2720,"Пересчитать фактические остатки пива")
    ledger=e.a.iiko.inventory
    ledger.iiko.enabled=True
    ledger.iiko.org="org"
    catalog,stock,config=_inventory_sources()
    catalog["products"]=[p for p in catalog["products"] if p["productId"] not in ("l","lb")]
    stock["stock"]=[p for p in stock["stock"] if p["productId"] not in ("l","lb")]
    config["approved_pairs"].pop("lb")
    now=datetime.now(timezone.utc).isoformat()
    with patch.object(ledger,"inputs",return_value=(catalog,stock,now,now,config)),patch("ops_agent.inventory_ledger.parse_count",side_effect=ValueError("old parser")):
        msg(e.a,2721,COUNT_MESSAGE,actor=201,chat=STAFF,reply_to_message={"message_id":2720})
    first=e.st.conn.execute("SELECT * FROM physical_inventory_reports WHERE id=2721").fetchone()
    assert first["status"]=="unresolved"
    with patch.object(ledger,"inputs",return_value=(catalog,stock,now,now,config)):
        msg(e.a,2722,f"/inventory_recover {n}")
        row=e.st.conn.execute("SELECT * FROM physical_inventory_reports WHERE id=2721").fetchone()
        assert row["observed_at"]==first["observed_at"] and row["raw_text"]==first["raw_text"]
        assert row["status"]=="unresolved"
        rows=json.loads(row["rows_json"])
        assert [x["actual"] for x in rows]==["22","19","77","3"]
        assert [x.get("product_id") for x in rows]==["z",None,"c","h"]
        assert "binding_error" in rows[1]
        assert e.st.conn.execute("SELECT COUNT(*) FROM physical_inventory_recovery").fetchone()[0]==1
        msg(e.a,2723,"/inventory_confirm 2721")
        assert not e.st.conn.execute("SELECT 1 FROM physical_inventory_counts").fetchone()


@pytest.mark.parametrize("target",[STAFF,EXPRESS])
def test_scoped_staff_send_checks_execution_and_delivery(local_env,target):
    e=local_env
    assert not agent_models.writes_enabled()
    assert agent_models.write_allowed("send_chat")
    assert agent_models.send_allowed(e.s,STAFF)
    assert not agent_models.send_allowed(e.s,EXPRESS)
    msg(e.a,2730,"Отправь рабочее сообщение")
    route(e)
    step(e,action("send_chat",{"chat":str(target),"text":"Проверьте склад"}))
    drain(e)
    click(e,2731,2730,"run")
    step(e)
    if target==STAFF:
        assert status(e,2730)=="waiting_delivery"
        drain(e)
        e.a.missions.reconcile()
        assert last_step(e,2730)["state"]=="done"
        assert json.loads(last_step(e,2730)["result"])["data"]["message_id"]>0
    else:
        assert last_step(e,2730)["state"]=="failed"
        assert not e.st.conn.execute("SELECT 1 FROM agent_delivery WHERE step_id=?",(last_step(e,2730)["id"],)).fetchone()
    assert not any(x[1]["chat_id"]==EXPRESS for x in e.tg.calls)

def test_staff_checklist_zero_model_uses_template_schedule_and_receipt(local_env):
    from datetime import datetime
    from ops_agent.jackclub.engine import MSK
    e=local_env
    now=datetime.now(MSK)
    game=now.replace(hour=19,minute=10,second=0,microsecond=0)
    with e.st.conn:
        e.st.conn.execute("INSERT INTO rshift_template(body,status,actor) VALUES(?,'active',?)",(json.dumps([["open","Проверить чистоту посуды"],["pre","Проверить готовность зала"]],ensure_ascii=False),OWNER))
    with patch.object(e.tools,"read_client",return_value=Mock()),patch("ops_agent.jackclub.transport.history",return_value=[{"id":44,"title":"HONOR & MORE","status":"IN_QUEUE","started_at":game}]):
        msg(e.a,2740,"Отправь Илье в STAFF чек-лист турнирного дня")
        assert e.a.missions.row(2740)["tier"]=="local"
        step(e)
        step(e)
        step(e)
        assert status(e,2740)=="wait_approval"
        drain(e)
        args=json.loads(last_step(e,2740)["args"])
        assert args["chat"]==str(STAFF)
        assert "Проверить чистоту посуды" in args["text"] and "HONOR & MORE" in args["text"]
        assert "Персональных поручений в учёте сейчас нет" in args["text"]
        assert not any(x[1]["chat_id"]==STAFF for x in e.tg.calls)
        click(e,2741,2740,"run")
        step(e)
        assert status(e,2740)=="waiting_delivery"
        drain(e)
        e.a.missions.reconcile()
        step(e)
        assert status(e,2740)=="verified"
        assert not e.model.calls
        assert len([x for x in e.tg.calls if x[1]["chat_id"]==STAFF])==1

def test_staff_checklist_not_sent_without_today_tournament(local_env):
    e=local_env
    with e.st.conn:
        e.st.conn.execute("INSERT INTO rshift_template(body,status,actor) VALUES(?,'active',?)",(json.dumps([["open","Проверить посуду"]],ensure_ascii=False),OWNER))
    with patch.object(e.tools,"read_client",return_value=Mock()),patch("ops_agent.jackclub.transport.history",return_value=[]):
        msg(e.a,2750,"Отправь Илье в STAFF чек-лист турнирного дня")
        step(e)
        step(e)
        step(e)
        assert status(e,2750)=="blocked"
        assert "турнир" in e.a.missions.row(2750)["final"]
        assert not e.model.calls
        assert not e.st.conn.execute("SELECT 1 FROM agent_delivery").fetchone()


@pytest.mark.parametrize("terminal_state",["blocked","expired"])
def test_jack8_terminal_context_retains_facts_not_permissions(env,terminal_state):
    e=env
    msg(e.a,23001,"Проверь расходные позиции")
    route(e)
    with e.st.conn:
        e.a.missions.set(23001,"plan",context=json.dumps([
            {"prompt":"Это повторная закупка или дубль?","owner_answer":"Это повторная закупка"},
            {"prompt":"Подтверди запись","owner_answer":"Подтверждаю"}]))
        e.a.missions.terminal(23001,terminal_state,"Расчёт пока не завершён.")
    drain(e)
    msg(e.a,23002,"Давай тогда посчитаем итоговое количество")
    m=e.a.missions.row(23002)
    assert m is not None and m["status"]=="plan" and m["tier"]=="fast" and m["active_step"] is None
    ctx=json.loads(m["context"])[0]
    assert ctx["previous_mission"]==23001
    assert ctx["prior_clarifications"]==[{"prompt":"Это повторная закупка или дубль?","owner_answer":"Это повторная закупка","source_mission":23001}]
    assert not e.st.conn.execute("SELECT 1 FROM agent_step_approvals").fetchone()
    from ops_agent.agent_runtime import answered_question,carry_clarifications
    assert answered_question(json.loads(m["context"]),"Это повторная закупка или дубль?")
    assert carry_clarifications(m)==ctx["prior_clarifications"]


def test_jack_unified_supply_plan_is_read_only_and_queryable(local_env):
    from unittest.mock import patch
    from ops_agent.agent_tools import REGISTRY
    e=local_env
    assert REGISTRY["supply_plan"].effect=="read"
    payload={"forecast":[
        {"product_id":"a","name":"Корона","category":"beer","suggested_qty":12,"supplier":"metro","reasons":[]},
        {"product_id":"b","name":"Pringles","category":"snacks","suggested_qty":None,"supplier":None,"reasons":["поставщик не подтвержден"]},
        {"product_id":"c","name":"Lay's","category":"snacks","suggested_qty":5,"supplier":"aqualand","reasons":[]}],
        "baskets":[{"supplier":"metro","name":"METRO","status":"draft_only","units":12,
                    "estimated_total":1200,"lines":[{"product_id":"a","name":"Корона","category":"beer","suggested_qty":12}],"reasons":["черновик"]},
                   {"supplier":"aqualand","name":"Акваленд","status":"draft_only","units":5,
                    "estimated_total":500,"lines":[{"product_id":"c","name":"Lay's","category":"snacks","suggested_qty":5}],"reasons":[]}],
        "coverage":{"7":7,"30":30,"90":90},"stock_at":"2026-12-13T10:00:00+00:00",
        "horizon_days":7,"method":"synthetic","suppliers":{"aqualand":{"name":"Акваленд","minimum_rub":10000,"contact":"private"}},
        "off_ledger_items":{},"notice":"Только прогноз.","order_submission":False}
    from types import SimpleNamespace
    with patch.object(e.tools,"domain",return_value=SimpleNamespace(iiko=SimpleNamespace(enabled=True))):
        with patch("ops_agent.control_supply.read_stock_snapshot",return_value={"stock_at":"2026-12-13T10:00:00+00:00"}) as stock:
            with patch("ops_agent.control_supply.build_supply_forecast",return_value=payload) as forecast:
                with patch.object(e.tools,"tournaments",return_value={"state":"done","data":{"items":[]}}):
                    all_data=e.tools.supply_plan({},{"actor":e.s.owner_user_id})
                    metro=e.tools.supply_plan({"query":"metro"},{"actor":e.s.owner_user_id})
                    pringles=e.tools.supply_plan({"query":"pringles"},{"actor":e.s.owner_user_id})
                    aqualand=e.tools.supply_plan({"query":"Акваленд"},{"actor":e.s.owner_user_id})
    assert stock.call_count==4 and forecast.call_count==4
    assert all_data["data"]["order_submission"] is False
    assert all_data["data"]["items_total"]==3
    assert all_data["data"]["items"][0]["planning_status"]=="recommended"
    assert all_data["data"]["supplier_policy_configured"] is True
    assert all_data["data"]["supplier_routing_configured"] is True
    assert "contact" not in all_data["data"]["suppliers"]["aqualand"]
    assert len(metro["data"]["baskets"])==1 and metro["data"]["baskets"][0]["supplier"]=="metro"
    assert [x["name"] for x in pringles["data"]["items"]]==["Pringles"]
    assert [x["name"] for x in aqualand["data"]["items"]]==["Lay's"]
    assert aqualand["data"]["baskets"][0]["supplier"]=="aqualand"
    assert e.model.calls==[]


def test_agent_inventory_review_hides_staff_identity_and_fingerprints_source(local_env):
    from types import SimpleNamespace
    from ops_agent.inventory_ledger import InventoryLedger,pack
    from ops_agent.agent_tools import REGISTRY
    e=local_env
    d=SimpleNamespace(enabled=True,org="club",path="unused",audit_config=lambda:{})
    ledger=InventoryLedger(e.s,e.st,d)
    d.inventory=ledger
    with e.st.conn:
        e.st.conn.execute("""INSERT INTO physical_inventory_reports
            (id,organization_id,item_id,actor,source_chat,raw_text,observed_at,catalog_at,stock_at,rows_json,status,reason)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (7001,"club",44,999,-100,"employee private raw message","2026-12-13T10:00:00+00:00",
             "catalog","stock",pack([{"name":"Корона","actual":"12","system":"10","sold":"2","product_id":"p1","store_id":"s1","unit_id":"u1","extraction":"model_proposal","source_evidence":"employee named private person"}]),
             "pending",""))
    e.tools.domain=lambda:SimpleNamespace(iiko=d)
    result=e.tools.invoke("inventory_review",{"limit":5},{"actor":e.s.owner_user_id})
    item=result["data"]["items"][0]
    assert item["report_id"]==7001 and item["status"]=="pending"
    assert item["positions_count"]==1 and "Корона" in item["positions"]
    assert len(item["fingerprint"])==64 and item["iiko_changed"] is False
    assert "raw_text" not in item and "actor" not in item and "source_chat" not in item
    assert "employee named private person" not in item["positions"]
    assert REGISTRY["inventory_review"].effect=="read"
    assert REGISTRY["inventory_approve"].effect=="write"
    assert REGISTRY["inventory_cancel"].effect=="write"

def test_agent_inventory_approve_requires_fresh_fingerprint_and_owner_write_gate(local_env):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from ops_agent.inventory_ledger import InventoryLedger,pack
    from ops_agent.inventory_ledger import report_fingerprint
    from ops_agent.agent_tools import ToolBlocked
    e=local_env
    d=SimpleNamespace(enabled=True,org="club",path="unused",audit_config=lambda:{})
    ledger=InventoryLedger(e.s,e.st,d)
    d.inventory=ledger
    with e.st.conn:
        e.st.conn.execute("""INSERT INTO physical_inventory_reports
            (id,organization_id,item_id,actor,source_chat,raw_text,observed_at,catalog_at,stock_at,rows_json,status,reason)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (7002,"club",45,999,-100,"raw count","2026-12-13T10:00:00+00:00",
             "catalog","stock",pack([{"name":"Корона","actual":"12","system":"10","sold":"2","product_id":"p1","store_id":"s1","unit_id":"u1"}]),
             "pending",""))
    e.tools.domain=lambda:SimpleNamespace(iiko=d)
    row=e.st.conn.execute("SELECT * FROM physical_inventory_reports WHERE id=7002").fetchone()
    fingerprint=report_fingerprint(row)
    ledger.owner_command=Mock(side_effect=lambda command,actor: (
        e.st.conn.execute("UPDATE physical_inventory_reports SET status='approved' WHERE id=7002"),
        "Пересчёт принят; iiko не изменена.")[1])
    with e.st.conn:
        e.st.conn.execute("UPDATE physical_inventory_reports SET reason='изменено' WHERE id=7002")
    with pytest.raises(ToolBlocked):
        e.tools.invoke("inventory_approve",{"report_id":7002,"fingerprint":fingerprint},{"actor":e.s.owner_user_id})
    ledger.owner_command.assert_not_called()
    row=e.st.conn.execute("SELECT * FROM physical_inventory_reports WHERE id=7002").fetchone()
    fingerprint=report_fingerprint(row)
    result=e.tools.invoke("inventory_approve",{"report_id":7002,"fingerprint":fingerprint},{"actor":e.s.owner_user_id})
    assert result["data"]["status"]=="approved" and result["data"]["iiko_changed"] is False
    ledger.owner_command.assert_called_once_with("/inventory_confirm 7002",e.s.owner_user_id)

def test_agent_inventory_cancel_preserves_source_and_checks_owner(local_env):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from ops_agent.inventory_ledger import InventoryLedger,pack,report_fingerprint
    from ops_agent.agent_tools import ToolBlocked
    e=local_env
    d=SimpleNamespace(enabled=True,org="club",path="unused",audit_config=lambda:{})
    ledger=InventoryLedger(e.s,e.st,d)
    d.inventory=ledger
    with e.st.conn:
        e.st.conn.execute("""INSERT INTO physical_inventory_reports
            (id,organization_id,item_id,actor,source_chat,raw_text,observed_at,catalog_at,stock_at,rows_json,status,reason)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (7003,"club",46,999,-100,"raw count","2026-12-13T10:00:00+00:00",
             "catalog","stock",pack([{"name":"Вода","actual":"3","system":"2","sold":"1","product_id":"p2","store_id":"s1","unit_id":"u1"}]),
             "unresolved","Нужно уточнить SKU"))
    e.tools.domain=lambda:SimpleNamespace(iiko=d)
    row=e.st.conn.execute("SELECT * FROM physical_inventory_reports WHERE id=7003").fetchone()
    fingerprint=report_fingerprint(row)
    ledger.owner_command=Mock(side_effect=lambda command,actor: (
        e.st.conn.execute("UPDATE physical_inventory_reports SET status='cancelled' WHERE id=7003"),
        "Пересчёт отклонён. Исходный отчёт сохранён.")[1])
    with pytest.raises(ToolBlocked):
        e.tools.invoke("inventory_cancel",{"report_id":7003,"fingerprint":fingerprint},{"actor":12345})
    result=e.tools.invoke("inventory_cancel",{"report_id":7003,"fingerprint":fingerprint},{"actor":e.s.owner_user_id})
    assert result["data"]["status"]=="cancelled" and result["data"]["source_preserved"] is True
    assert ledger.owner_command.call_args.args==("/inventory_cancel 7003",e.s.owner_user_id)


def _agent_supply_forecast_fixture():
    return {
        "mode": "planning_only",
        "order_submission": False,
        "date": "2026-12-14",
        "items_truncated": False,
        "items": [
            {"planning_status": "recommended", "product_id": "water-01", "name": "Вода",
             "unit": "шт", "balance": "3", "suggested_qty": 12, "supplier": "opttrade",
             "historical_unit_price": "90.00", "price_date": "2026-12-13", "reasons": []},
            {"planning_status": "blocked", "product_id": "milk-02", "name": "Молоко",
             "unit": "шт", "balance": None, "suggested_qty": None, "supplier": None,
             "historical_unit_price": None, "price_date": None,
             "reasons": ["поставщик не подтверждён"]},
        ],
        "baskets": [{"supplier": "opttrade", "name": "Опттрейд", "status": "draft_only",
                     "minimum_rub": "5000", "reasons": [], "lines_truncated": False}],
        "suppliers": {"opttrade": {"name": "Опттрейд", "minimum_rub": "5000"}},
        "coverage": {"7": 7, "30": 30, "90": 90},
        "horizon_days": 8,
        "calendar_available": False,
        "stock_at": "2026-12-14T10:00:00+00:00",
        "catalog_at": "2026-12-14T09:00:00+00:00",
        "method": "Прямые продажи товаров за закрытые дни.",
        "off_ledger_items": {},
    }


def test_agent_supply_draft_creates_verified_local_xlsx_without_external_write(env,monkeypatch):
    from io import BytesIO
    from hashlib import sha256
    from openpyxl import load_workbook

    e=env
    monkeypatch.setenv("HJOPS_FILES_ENABLED","true")
    step_row={"id":9001,"mission_id":9000,"actor":OWNER}
    source_id=8999
    source_result={"state":"done","data":_agent_supply_forecast_fixture()}
    with e.st.conn:
        e.st.conn.execute("INSERT INTO agent_steps VALUES(?,?,?,?,?,?,?,?)",
            (source_id,9000,"supply_plan",json.dumps({"query":"Опттрейд"}),"done",
             json.dumps(source_result,ensure_ascii=False),time.time(),time.time()))
    e.tools.supply_plan=Mock(side_effect=AssertionError("draft must reuse the exact prior supply_plan result"))
    result=e.tools.supply_draft({"source_step":source_id},step_row)

    assert result["state"]=="done"
    data=result["data"]
    assert data["kind"]=="procurement_draft"
    assert data["mode"]=="draft_only"
    assert data["order_submission"] is False
    assert data["supplier_notified"] is False
    assert data["payment_performed"] is False
    assert data["iiko_write"] is False
    assert data["line_count"]==1 and data["supplier_count"]==1
    assert data["blocked_product_count"]==1 and data["supplier_check_count"]==1
    e.tools.supply_plan.assert_not_called()
    assert data["source_step"]==source_id

    row=e.st.conn.execute("SELECT * FROM agent_artifacts WHERE id=?",(9001,)).fetchone()
    assert row and row["mission_id"]==9000 and row["actor"]==OWNER
    assert row["sha"]==data["sha"]==sha256(row["data"]).hexdigest()
    workbook=load_workbook(BytesIO(row["data"]),data_only=False)
    try:
        supplier=next(workbook[name] for name in workbook.sheetnames if "Опттрейд" in name)
        assert supplier["B2"].value=="Вода"
        assert supplier["C2"].value==12
        blockers=next(workbook[name] for name in workbook.sheetnames if "проверки" in name)
        assert any(blockers.cell(r,2).value=="Молоко" for r in range(2,blockers.max_row+1))
    finally:
        workbook.close()
    assert e.st.conn.execute("SELECT COUNT(*) FROM outgoing WHERE event_key=?",(f"agent-send:{step_row['id']}",)).fetchone()[0]==0
    assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==0


def test_supply_draft_send_requires_owner_confirmation_and_is_owner_only(env,monkeypatch):
    import hashlib
    from ops_agent.filedesk import MIMES,render_document

    e=env
    monkeypatch.setenv("HJOPS_AGENT_WRITE_ENABLED","false")
    monkeypatch.setenv("HJOPS_AGENT_LOCAL_WRITE_ENABLED","true")
    monkeypatch.setenv("HJOPS_FILES_ENABLED","true")
    assert agent_models.write_allowed("supply_draft_send") is True
    assert agent_models.write_allowed("artifact_send") is False
    with pytest.raises(ToolBlocked):
        REGISTRY["supply_draft_send"].validate({"artifact_id":9002,"sha":"a"*64,"chat":"-100","caption":"Черновик"})

    mission_id=90
    artifact_id=9002
    blob=render_document("xlsx",{"title":"Черновик","sections":[],"tables":[{"name":"Заказ","rows":[["Позиция"],["Вода"]]}]})
    digest=hashlib.sha256(blob).hexdigest()
    with e.st.conn:
        e.st.conn.execute("INSERT INTO agent_artifacts VALUES(?,?,?,?,?,?,?,?)",
            (artifact_id,mission_id,OWNER,"jack_supply_test.xlsx",MIMES["xlsx"],digest,blob,time.time()))

    msg(e.a,mission_id,"Отправь мне черновик закупки")
    route(e)
    step(e,action("supply_draft_send",{
        "artifact_id":artifact_id,"sha":digest,"chat":"owner",
        "caption":"Черновик закупки — только для проверки",
    }))
    assert status(e,mission_id)=="wait_approval"
    drain(e)
    assert not any(method=="sendDocument" for method,_ in e.tg.calls)

    msg(e.a,mission_id+1,"Да")
    assert status(e,mission_id)=="execute"
    step(e)
    assert status(e,mission_id)=="waiting_delivery"
    drain(e)

    documents=[payload for method,payload in e.tg.calls if method=="sendDocument"]
    assert len(documents)==1
    assert documents[0]["chat_id"]==OWNER
    assert documents[0]["name"]=="jack_supply_test.xlsx"
    delivery=e.st.conn.execute("SELECT status,message_id FROM agent_delivery WHERE step_id=?",
                               (last_step(e,mission_id)["id"],)).fetchone()
    assert delivery and delivery["status"]=="delivered" and type(delivery["message_id"]) is int
    assert e.st.conn.execute("SELECT COUNT(*) FROM outgoing WHERE target_chat_id=? AND event_key LIKE 'agent-send:%'",
                             (STAFF,)).fetchone()[0]==0


def test_agent_supply_draft_rejects_stale_or_cross_mission_source(env,monkeypatch):
    from ops_agent.agent_tools import ToolBlocked

    e=env
    monkeypatch.setenv("HJOPS_FILES_ENABLED","true")
    source_id=8998
    source_result={"state":"done","data":_agent_supply_forecast_fixture()}
    with e.st.conn:
        e.st.conn.execute("INSERT INTO agent_steps VALUES(?,?,?,?,?,?,?,?)",
            (source_id,9000,"supply_plan",json.dumps({"query":""}),"done",
             json.dumps(source_result,ensure_ascii=False),time.time()-1000,time.time()-1000))
    with pytest.raises(ToolBlocked,match="15 минут"):
        e.tools.supply_draft({"source_step":source_id},{"id":9001,"mission_id":9000,"actor":OWNER})
    with e.st.conn:
        e.st.conn.execute("UPDATE agent_steps SET updated=? WHERE id=?",(time.time(),source_id))
    with pytest.raises(ToolBlocked,match="15 минут"):
        e.tools.supply_draft({"source_step":source_id},{"id":9002,"mission_id":9001,"actor":OWNER})


def test_agent_supply_draft_rejects_older_successful_plan_when_newer_exists(env,monkeypatch):
    from ops_agent.agent_tools import ToolBlocked

    e=env
    monkeypatch.setenv("HJOPS_FILES_ENABLED","true")
    payload=json.dumps({"state":"done","data":_agent_supply_forecast_fixture()},ensure_ascii=False)
    now=time.time()
    with e.st.conn:
        for sid in (8997,8998):
            e.st.conn.execute("INSERT INTO agent_steps VALUES(?,?,?,?,?,?,?,?)",
                (sid,9000,"supply_plan",json.dumps({"query":""}),"done",payload,now,now))
    with pytest.raises(ToolBlocked,match="последний успешный"):
        e.tools.supply_draft({"source_step":8997},{"id":9001,"mission_id":9000,"actor":OWNER})


def _mission_outgoing(e,i):
    return [dict(row) for row in e.st.conn.execute(
        "SELECT event_key,text,reply_markup_json FROM outgoing WHERE event_key LIKE ? ORDER BY id",
        (f"agent:{i}:%",))]


def test_quiet_owner_read_one_final_even_after_clarification(env):
    e=env
    msg(e.a,91001,"Проверь состояние работы клуба")
    assert _mission_outgoing(e,91001)==[]
    route(e)
    step(e,action(kind="ask",message="За какой период?"))
    drain(e)
    assert [r["text"] for r in _mission_outgoing(e,91001)]==["За какой период?"]
    msg(e.a,91002,"За сегодня")
    assert status(e,91001)=="plan"
    assert len(_mission_outgoing(e,91001))==1
    step(e,action("health"))
    step(e)
    step(e,action(kind="finish",message="Состояние проверено.",evidence=[last_step(e,91001)["id"]]))
    assert status(e,91001)=="answered"
    assert [r["text"] for r in _mission_outgoing(e,91001)]==["За какой период?","Состояние проверено."]


def test_quiet_write_still_requires_exact_approval_and_receipt(env):
    e=env
    msg(e.a,91010,"Поручи Артёму проверить склад")
    route(e)
    step(e,action("task_create",{"assignee":"Артём","summary":"Проверить склад"}))
    assert status(e,91010)=="wait_approval"
    assert len(_mission_outgoing(e,91010))==1
    assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==0
    drain(e)
    msg(e.a,91011,"Да")
    assert status(e,91010)=="execute"
    step(e)
    assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==1
    step(e,action(kind="finish",message="Поручение зарегистрировано.",evidence=[last_step(e,91010)["id"]]))
    rows=_mission_outgoing(e,91010)
    assert len(rows)==2
    assert rows[-1]["text"]=="Поручение зарегистрировано.\n\nВыполнение подтверждено."
    assert status(e,91010)=="verified"


def test_referential_question_during_read_is_kept_without_ack(env):
    e=env
    msg(e.a,91020,"Проверь состояние клуба")
    route(e)
    step(e,action("health"))
    msg(e.a,91021,"А какие из этих проблем самые критичные?")
    assert e.a.missions.row(91021) is None
    assert not _mission_outgoing(e,91020)
    step(e)
    step(e,action(kind="finish",message="Критические проблемы не подтверждены.",evidence=[last_step(e,91020)["id"]]))
    context=json.loads(e.model.calls[-1]["input"])["clarifications"]
    assert any("критичные" in x.get("owner_answer","") for x in context)
    assert len(_mission_outgoing(e,91020))==1


def test_inflight_model_result_cannot_ignore_new_owner_question(env,monkeypatch):
    e=env
    msg(e.a,91030,"Проверь состояние клуба")
    route(e)
    step(e,action("health"))
    step(e)
    sid=last_step(e,91030)["id"]
    original=e.model.create
    def concurrent_response(**kwargs):
        # A separate Store represents Telegram receiver while worker waits for AI.
        other=Store(e.s.database_path)
        try:
            receiver=OperationsAgent(e.s,other)
            msg(receiver,91031,"А какие из этих проблем самые критичные?")
        finally:
            other.conn.close()
        return original(**kwargs)
    monkeypatch.setattr(e.model,"create",concurrent_response)
    step(e,action(kind="finish",message="Устаревший ответ.",evidence=[sid]))
    assert status(e,91030)=="plan"
    assert not _mission_outgoing(e,91030)
    monkeypatch.setattr(e.model,"create",original)
    step(e,action(kind="finish",message="Критические проблемы не подтверждены.",evidence=[sid]))
    assert status(e,91030)=="answered"
    assert "критичные" in json.loads(e.model.calls[-1]["input"])["clarifications"][-1]["owner_answer"]
    assert len(_mission_outgoing(e,91030))==1


def test_insufficient_review_replans_once_instead_of_immediate_failure(env,monkeypatch):
    e=env
    monkeypatch.setenv("HJOPS_AGENT_REVIEW_ENABLED","true")
    msg(e.a,91040,"Проверь состояние клуба и задачи")
    route(e)
    step(e,action("health"))
    step(e)
    first=last_step(e,91040)["id"]
    e.model.answers.extend([
        action(kind="finish",message="Всё проверено.",evidence=[first]),
        {"verdict":"insufficient","message":"Не проверены открытые задачи.","evidence":[first]},
    ])
    step(e)
    assert status(e,91040)=="plan"
    assert not _mission_outgoing(e,91040)
    step(e,action("tasks"))
    assert any(x.get("review_recovery") for x in json.loads(e.model.calls[-1]["input"])["clarifications"])
    step(e)
    second=last_step(e,91040)["id"]
    e.model.answers.extend([
        action(kind="finish",message="Проверены службы и задачи.",evidence=[first,second]),
        {"verdict":"accept","message":"Проверены службы и задачи.","evidence":[first,second]},
    ])
    step(e)
    assert status(e,91040)=="answered"
    assert len(_mission_outgoing(e,91040))==1


def test_quiet_second_mission_does_not_allow_unanchored_approval_of_first(env):
    e=env
    msg(e.a,91050,"Поручи Артёму проверить склад")
    route(e)
    step(e,action("task_create",{"assignee":"Артём","summary":"Проверить склад"}))
    assert status(e,91050)=="wait_approval"
    drain(e)
    msg(e.a,91051,"Проверь состояние сервисов")
    assert status(e,91051)=="route"
    assert not _mission_outgoing(e,91051)
    msg(e.a,91052,"Да")
    assert status(e,91050)=="wait_approval"
    assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==0
    assert e.a.missions.row(91052) is None
    click(e,91053,91050,"run")
    assert status(e,91050)=="execute"


def test_operational_promise_without_tools_is_reviewed_and_replanned(env,monkeypatch):
    e=env
    monkeypatch.setenv("HJOPS_AGENT_REVIEW_ENABLED","true")
    msg(e.a,91060,"Поручи Артёму проверить склад")
    route(e)
    e.model.answers.extend([
        action(kind="finish",message="Хорошо, поручу Артёму."),
        {"verdict":"insufficient","message":"Поручение не зарегистрировано, нужен инструмент task_create.","evidence":[]},
    ])
    step(e)
    assert status(e,91060)=="plan"
    assert not _mission_outgoing(e,91060)
    step(e,action("task_create",{"assignee":"Артём","summary":"Проверить склад"}))
    assert status(e,91060)=="wait_approval"
    assert len(_mission_outgoing(e,91060))==1
    assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==0
    drain(e)
    click(e,91061,91060,"run")
    step(e)
    sid=last_step(e,91060)["id"]
    e.model.answers.extend([
        action(kind="finish",message="Поручение зарегистрировано.",evidence=[sid]),
        {"verdict":"accept","message":"Поручение зарегистрировано.","evidence":[sid]},
    ])
    step(e)
    assert status(e,91060)=="verified"
    assert len(_mission_outgoing(e,91060))==2
    assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==1


def test_review_does_not_require_tool_for_general_conversation(env,monkeypatch):
    e=env
    monkeypatch.setenv("HJOPS_AGENT_REVIEW_ENABLED","true")
    msg(e.a,91070,"Объясни, что означает слово рентабельность")
    route(e)
    e.model.answers.extend([
        action(kind="finish",message="Рентабельность — отношение прибыли к выбранной базе."),
        {"verdict":"accept","message":"Определение корректно.","evidence":[]},
    ])
    step(e)
    assert status(e,91070)=="answered"
    assert last_step(e,91070) is None
    assert len(_mission_outgoing(e,91070))==1


def test_failed_read_followed_by_exact_success_is_not_reported_as_unfinished(env,monkeypatch):
    e=env
    msg(e.a,91080,"Проверь состояние сервисов")
    route(e)
    step(e,action("health"))
    invoke=e.tools.invoke
    monkeypatch.setattr(e.tools,"invoke",Mock(side_effect=ToolBlocked("Источник временно недоступен")))
    step(e)
    assert last_step(e,91080)["state"]=="failed"
    monkeypatch.setattr(e.tools,"invoke",invoke)
    step(e,action("health"))
    step(e)
    sid=last_step(e,91080)["id"]
    assert last_step(e,91080)["state"]=="done"
    step(e,action(kind="finish",message="Сервисы проверены.",evidence=[sid]))
    assert status(e,91080)=="answered"
    assert _mission_outgoing(e,91080)[0]["text"]=="Сервисы проверены."


def test_quiet_active_mission_does_not_pass_bare_confirmation_to_legacy(env,monkeypatch):
    e=env
    msg(e.a,91090,"Проверь состояние сервисов")
    assert status(e,91090)=="route"
    legacy=Mock(side_effect=AssertionError("unanchored confirmation must not reach legacy approvals"))
    monkeypatch.setattr(e.a.owner_intents,"followup",legacy)
    msg(e.a,91091,"Да")
    legacy.assert_not_called()
    assert e.a.missions.row(91091) is None
    assert status(e,91090)=="route"


def test_active_goal_accepts_plain_owner_correction_without_new_mission(env):
    e=env
    msg(e.a,92001,"Проверь состояние клуба")
    route(e)
    step(e,action("health"))
    msg(e.a,92002,"Нет, меня интересуют ещё открытые задачи.")
    assert e.a.missions.row(92002) is None
    ctx=json.loads(e.a.missions.row(92001)["context"])
    assert ctx[-1]["inflight_amendment"] is True
    assert "открытые задачи" in ctx[-1]["owner_answer"]
    assert not _mission_outgoing(e,92001)
    step(e)
    step(e,action("tasks"))
    step(e)
    ids=[x["id"] for x in e.a.missions.evidence(92001)]
    step(e,action(kind="finish",message="Проверены службы и поручения.",evidence=ids))
    assert status(e,92001)=="answered"
    assert len(_mission_outgoing(e,92001))==1


def test_reply_to_original_goal_selects_exact_active_read(env):
    e=env
    msg(e.a,92011,"Проверь состояние клуба")
    msg(e.a,92012,"Собери данные о складе")
    msg(e.a,92013,"Нужна также проверка поручений",reply_to_message={"message_id":92011})
    assert e.a.missions.row(92013) is None
    assert "поручений" in json.loads(e.a.missions.row(92011)["context"])[-1]["owner_answer"]
    assert not json.loads(e.a.missions.row(92012)["context"])
    assert not _mission_outgoing(e,92011)


@pytest.mark.parametrize("already_read",[False,True])
def test_amendment_promotes_deterministic_read_and_preserves_receipt(env,monkeypatch,already_read):
    e=env
    monkeypatch.setenv("HJOPS_AGENT_DETERMINISTIC_ENABLED","true")
    msg(e.a,92021,"Покажи задачи")
    assert e.a.missions.workflow_definition(92021)["kind"]=="read"
    if already_read:
        step(e)
        step(e)
        first=last_step(e,92021)["id"]
    msg(e.a,92022,"И ещё проверь состояние сервисов")
    assert e.a.missions.row(92022) is None
    assert not _mission_outgoing(e,92021)
    step(e)
    assert e.a.missions.workflow_definition(92021) is None
    assert e.a.missions.row(92021)["tier"]=="fast"
    assert not e.model.calls
    assert json.loads(e.a.missions.row(92021)["context"])[-1]["previous_read_workflow"]["tool"]=="tasks"
    if not already_read:
        step(e,action("tasks"))
        step(e)
        first=last_step(e,92021)["id"]
    step(e,action("health"))
    assert json.loads(e.model.calls[-1]["input"])["prior_steps"][0]["id"]==first
    step(e)
    ids=[x["id"] for x in e.a.missions.evidence(92021)]
    step(e,action(kind="finish",message="Поручения и службы проверены.",evidence=ids))
    assert status(e,92021)=="answered"
    assert len(_mission_outgoing(e,92021))==1


def test_original_goal_reply_is_not_write_approval_and_card_is_readable(env):
    e=env
    msg(e.a,92031,"Поручи Артёму проверить склад")
    route(e)
    step(e,action("task_create",{"assignee":"Артём","summary":"Проверить склад"}))
    rows=_mission_outgoing(e,92031)
    assert "Создать поручение" in rows[0]["text"]
    assert "Исполнитель:" in rows[0]["text"]
    assert "Проверить склад" in rows[0]["text"]
    assert "task_create" not in rows[0]["text"]
    drain(e)
    msg(e.a,92032,"Да",reply_to_message={"message_id":92031})
    assert status(e,92031)=="wait_approval"
    assert not e.st.conn.execute("SELECT 1 FROM agent_step_approvals").fetchone()
    click(e,92033,92031,"run")
    assert status(e,92031)=="execute"
    step(e)
    assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==1


def test_pure_read_context_does_not_amend_approved_write(env):
    e=env
    msg(e.a,92041,"Поручи Артёму проверить склад")
    route(e)
    step(e,action("task_create",{"assignee":"Артём","summary":"Проверить склад"}))
    drain(e)
    click(e,92042,92041,"run")
    before=e.a.missions.row(92041)
    msg(e.a,92043,"Поправка: другой исполнитель",reply_to_message={"message_id":92041})
    assert status(e,92041)=="execute"
    assert e.a.missions.row(92041)["context"]==before["context"]
    assert "Уточнение не применено" in _mission_outgoing(e,92041)[-1]["text"]
    assert last_step(e,92041)["state"]=="approved"


def test_anchored_correction_invalidates_old_unapproved_write_card(env):
    e=env
    msg(e.a,92051,"Поручи Артёму проверить склад")
    route(e)
    step(e,action("task_create",{"assignee":"Артём","summary":"Проверить склад"}))
    drain(e)
    old=e.a.missions.row(92051)
    old_mid=e.st.conn.execute("SELECT sent_message_id FROM outgoing WHERE id=?",(old["prompt_id"],)).fetchone()[0]
    old_step=last_step(e,92051)["id"]
    msg(e.a,92052,"Нужно поручить Илье",reply_to_message={"message_id":92051})
    assert status(e,92051)=="plan"
    assert last_step(e,92051)["state"]=="superseded"
    with e.st.conn:
        assert not e.a.missions.decide(old,"run")
    click(e,92053,92051,"run",mid=old_mid,revision=old["revision"])
    assert status(e,92051)=="plan"
    assert not e.st.conn.execute("SELECT 1 FROM agent_step_approvals WHERE step_id=?",(old_step,)).fetchone()
    step(e,action("task_create",{"assignee":"Илья","summary":"Проверить склад"}))
    assert status(e,92051)=="wait_approval"
    assert last_step(e,92051)["id"]!=old_step
    assert e.st.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==0


def test_original_goal_reply_answers_delivered_question(env):
    e=env
    msg(e.a,92061,"Проверь ситуацию с продажами")
    route(e)
    step(e,action(kind="ask",message="За какой период?"))
    drain(e)
    msg(e.a,92062,"За вчера",reply_to_message={"message_id":92061})
    assert e.a.missions.row(92062) is None
    assert status(e,92061)=="plan"
    assert json.loads(e.a.missions.row(92061)["context"])[-1]["owner_answer"]=="За вчера"
    assert len(_mission_outgoing(e,92061))==1


def test_explicit_correction_to_latest_card_requires_new_approval(env):
    e=env
    msg(e.a,92071,"Поручи Артёму проверить склад")
    route(e)
    step(e,action("task_create",{"assignee":"Артём","summary":"Проверить склад"}))
    drain(e)
    old=last_step(e,92071)["id"]
    msg(e.a,92072,"Поправка: поручить Илье")
    assert e.a.missions.row(92072) is None
    assert status(e,92071)=="plan"
    assert last_step(e,92071)["id"]==old
    assert last_step(e,92071)["state"]=="superseded"
    assert not e.st.conn.execute("SELECT 1 FROM agent_step_approvals").fetchone()
