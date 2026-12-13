"""Control Mini App authentication, exact approvals and real mission adapter."""
import hashlib
import hmac
import json
import time
from io import BytesIO
from urllib.parse import urlencode

import pytest

from ops_agent.control_app import authenticate, Control, Rejected, make_app, request_key
from test_ops_agent_runtime import env as _runtime_env, drain, route, OWNER

# Reuse the shared pytest fixture explicitly.
env = _runtime_env

TOKEN="synthetic-test-token"
ORIGIN="https://control.example.invalid"

def signed(uid=OWNER,stamp=None,extra=None):
    values={"auth_date":str(int(time.time()) if stamp is None else stamp),
            "user":json.dumps({"id":uid,"first_name":"Test"},separators=(",",":")),
            "query_id":"test"}
    values.update(extra or {})
    key=hmac.digest(b"WebAppData",TOKEN.encode(),"sha256")
    values["hash"]=hmac.new(key,"\n".join(f"{k}={v}" for k,v in sorted(values.items())).encode(),hashlib.sha256).hexdigest()
    return urlencode(values)

def test_authentication_owner_age_signature_and_duplicates():
    now=1700000000
    assert authenticate(signed(stamp=now),TOKEN,OWNER,now=now)==OWNER
    for data in (signed(stamp=now-3601),signed(stamp=now+31),signed(stamp=now)+"&user=x",
                 signed(stamp=now).replace("Test","Changed"),""):
        with pytest.raises(Rejected) as exc:
            authenticate(data,TOKEN,OWNER,now=now)
        assert exc.value.status==401
    with pytest.raises(Rejected) as exc:
        authenticate(signed(999,now),TOKEN,OWNER,now=now)
    assert exc.value.status==403
    with pytest.raises(Rejected):
        authenticate(signed(True,now),TOKEN,OWNER,now=now)

def test_create_mission_is_idempotent_and_preserves_agent_routing(env):
    c=Control(env.s,env.st)
    p={"goal":"Проверь состояние клуба","request_id":"0123456789abcdef"}
    first=c.create_mission(p)
    assert first["id"]==str(request_key(p["request_id"],"mission"))
    assert first["status"]=="route"
    assert c.create_mission(p)==first
    with pytest.raises(Rejected):
        c.create_mission({**p,"goal":"Измени турнир"})
    assert env.st.conn.execute("SELECT COUNT(*) FROM agent_missions").fetchone()[0]==1
    assert int(first["id"])>2**53

def test_exact_delivered_button_and_stale_replay(env):
    c=Control(env.s,env.st)
    p={"goal":"Проверь состояние клуба","request_id":"0123456789abcdef"}
    ident=int(c.create_mission(p)["id"])
    route(env,"deep")
    assert c.desk.row(ident)["status"]=="wait_model"
    before=c.mission_list()[0]
    assert before.get("prompt_unavailable") and "prompt" not in before
    drain(env)
    m=c.mission_list()[0]
    assert m["prompt"]
    action=next(x["action"] for x in m["prompt"]["buttons"] if ":deep:" in x["action"])
    body={"id":str(ident),"action":action,"binding":m["prompt"]["binding"],"revision":m["revision"]}
    for tampered in ({**body,"binding":"wrong"},{**body,"revision":0},{**body,"action":"ag6:run:"+str(ident)+":"+str(m["revision"])}):
        with pytest.raises(Rejected):
            c.decide(tampered)
    assert c.desk.row(ident)["status"]=="wait_model"
    assert c.decide(body)["status"]=="plan"
    with pytest.raises(Rejected):
        c.decide(body)

def call(app,path,payload=None,auth=None,origin=ORIGIN,method="POST"):
    body=json.dumps(payload or {}).encode()
    env={"PATH_INFO":path,"REQUEST_METHOD":method,"HTTP_ORIGIN":origin,
         "CONTENT_TYPE":"application/json","CONTENT_LENGTH":str(len(body)),"wsgi.input":BytesIO(body)}
    if auth is not None:
        env["HTTP_AUTHORIZATION"]="tma "+auth
    response=[]
    raw=b"".join(app(env,lambda status,headers:response.append((status,headers))))
    return response[0][0],raw,dict(response[0][1])

def test_http_denies_nonowner_before_opening_data_and_serves_assets(env):
    app=make_app(env.s,TOKEN,ORIGIN)
    status,raw,headers=call(app,"/api/view",{"section":"missions"},signed(999))
    assert status.startswith("403")
    assert "Доступ только владельцу" in raw.decode()
    assert headers["Cache-Control"]=="no-store"
    assert call(app,"/api/view",{"section":"missions"},None)[0].startswith("401")
    assert call(app,"/api/view",{"section":"missions"},signed(),origin="https://evil.invalid")[0].startswith("403")
    status,raw,_=call(app,"/api/view",{"section":"missions"},signed())
    assert status.startswith("200") and json.loads(raw)["data"]["items"]==[]
    assert call(app,"/api/mission",{},signed(),method="GET")[0].startswith("405")
    status,raw,headers=call(app,"/",method="GET")
    assert status.startswith("200") and b"JACK CONTROL" in raw
    assert "Content-Security-Policy" in headers
    assert call(app,"/../../etc/passwd",method="GET")[0].startswith("404")

def test_unknown_section_and_disabled_write(env,monkeypatch):
    c=Control(env.s,env.st)
    with pytest.raises(Rejected):
        c.section("unknown",{})
    monkeypatch.setenv("HJOPS_OWNER_CONTROL_ENABLED","false")
    with pytest.raises(Rejected):
        c.create_mission({"goal":"Проверка","request_id":"0123456789abcdef"})


def test_stock_owner_categories_preserve_signed_rows_and_hide_inventory():
    from ops_agent.control_stock import organize_stock
    products = [
        {"productId":"a","name":"Корона","type":"GOODS","parentGroupId":"16aacd85-db1c-40f9-a8af-2135d9efc35e"},
        {"productId":"b","name":"Ле жарден груша","type":"GOODS","parentGroupId":"16aacd85-db1c-40f9-a8af-2135d9efc35e"},
        {"productId":"c","name":"Тарелка","type":"GOODS","parentGroupId":"77f254ec-47f1-421d-859a-e28a6f6f9d83"},
        {"productId":"d","name":"ТБАУ негаз.","type":"GOODS","parentGroupId":"87979c75-9969-45de-abc8-c2c19d2945ab"},
        {"productId":"e","name":"Новая позиция","type":"GOODS","parentGroupId":"unknown"},
    ]
    rows=[{"product_id":p["productId"],"name":p["name"],"estimated_quantity":-2,"members":[{"quantity":7},{"quantity":-9}],"reasons":["сверить"]} for p in products]
    visible,hidden=organize_stock(rows,{"products":products})
    assert hidden=={"inventory":1}
    assert {x["product_id"]:x["category"] for x in visible}=={"a":"beer","b":"drinks","d":"water","e":"review"}
    assert all(x["estimated_quantity"]==-2 and x["members"]==rows[0]["members"] and x["reasons"]==["сверить"] for x in visible)
    assert all("category" not in x for x in rows)


def test_supply_forecast_uses_only_valid_sales_and_same_unit_prices():
    from datetime import date,timedelta
    from decimal import Decimal
    from ops_agent.control_supply import plan_supply
    today=date(2026,12,8)
    catalog={"products":[{"productId":"p","name":"Корона","type":"GOODS","amountUnitId":"u"},{"productId":"a","name":"Корона БШ","type":"GOODS","amountUnitId":"u"}],
             "suppliers":[{"id":"s","name":"ООО Метро"}]}
    stock={"items":[{"product_id":"p","name":"Корона","unit_id":"u","unit":"шт","store_id":"bar","category":"beer",
                     "members":[{"product_id":"p"},{"product_id":"a"}],"estimated_quantity":3,"ready_for_planning":True,"reasons":[]}]}
    def sale(pid,amount,**kw):
        return {"DishId":pid,"OpenDate.Typed":str(today-timedelta(days=1)),"DishAmountInt":amount,"Storned":"FALSE","OrderDeleted":"NOT_DELETED","DeletedWithWriteoff":"NOT_DELETED",**kw}
    sales=[sale("p",60),sale("a",30),{**sale("p",999),"DeletedWithWriteoff":"DELETED_WITH_WRITEOFF"},{**sale("p",999),"Storned":"TRUE"}]
    invoices=[{"processed":True,"deleted":False,"counteragent":"s","date":"2026-12-01",
               "items":[{"product":"p","amountUnit":"u","containerId":"00000000-0000-0000-0000-000000000000","amount":30,"price":100},
                        {"product":"p","amountUnit":"kg","amount":1,"price":1}]}]
    policy={"suppliers":{"metro":{"name":"METRO","minimum_rub":10000,"expected_delivery_days":1}},
            "routing_review":{"named_candidates":{"metro":["Корона"]}}}
    result=plan_supply(stock,catalog,sales,invoices,policy,today,{7:7,30:30,90:90})
    row=result["forecast"][0]
    basket=result["baskets"][0]
    assert row["sales"]=={"7":Decimal(90),"30":Decimal(90),"90":Decimal(90)}
    assert row["daily_rate"]==3 and row["target"]==24 and row["suggested_qty"]==21
    assert row["historical_unit_price"]==100 and basket["estimated_total"]==2100
    assert any("ниже минимальной" in x for x in basket["reasons"])
    assert result["order_submission"] is False
    result=plan_supply(stock,catalog,sales,invoices,policy,today,{7:7,30:29,90:89})
    assert result["forecast"][0]["suggested_qty"] is None and result["baskets"][0]["units"]==0

def test_supply_missing_balance_and_qumi_minimum_and_multiple():
    from datetime import date,timedelta
    from ops_agent.control_supply import plan_supply
    today=date(2026,12,8)
    catalog={"products":[{"productId":"p","name":"Плов","type":"GOODS","amountUnitId":"u"},{"productId":"missing","name":"Гуляш","type":"GOODS","amountUnitId":"u"}]}
    stock={"items":[{"product_id":"p","name":"Плов","unit_id":"u","unit":"шт","store_id":"bar","category":"food","members":[{"product_id":"p"}],"estimated_quantity":3,"ready_for_planning":True,"reasons":[]}]}
    sales=[{"DishId":"p","OpenDate.Typed":str(today-timedelta(days=1)),"DishAmountInt":60,"Storned":"FALSE","OrderDeleted":"NOT_DELETED","DeletedWithWriteoff":"NOT_DELETED"}]
    policy={"suppliers":{"qumi":{"minimum_total_units":80,"line_multiple":10,"approximate_freezer_capacity_units":180}},
            "routing_review":{"named_candidates":{"qumi":["Плов","Гуляш"]}}}
    result=plan_supply(stock,catalog,sales,[],policy,today,{7:7,30:30,90:90})
    b=result["baskets"][0]
    assert b["units"]==20 and b["estimated_total"] is None
    assert any("меньше 80" in x for x in b["reasons"])
    assert any("сверка морозилок" in x for x in b["reasons"])
    missing=next(x for x in result["forecast"] if x["product_id"]=="missing")
    assert missing["balance"] is None and missing["suggested_qty"] is None
    stock["items"][0]["reasons"]=["неполный снимок"]
    assert plan_supply(stock,catalog,sales,[],policy,today,{7:7,30:30,90:90})["baskets"][0]["units"]==0

def test_dashboard_and_decisions_keep_native_actions_read_only(env):
    c=Control(env.s,env.st)
    data=c.decisions()
    assert data["waiting_count"]==0
    assert all(x["action"]=="telegram_only" for x in data["native"])
    assert c.db.execute("SELECT COUNT(*) FROM agent_missions").fetchone()[0]==0


def test_group_admission_distinguishes_requests_from_discussion(env):
    from ops_agent.ai import Finding
    from ops_agent.task_admission import explicit_action, admit_group
    from test_ops_agent_runtime import STAFF, EXPRESS
    f=Finding(True,"test")
    for s in ("да решили зафризауться, хотя он чуть дешевле для кассы, наверное",
              "Сейчас прикинем. Можно и через тренера. @MIMalex кстати не помнишь в сити, у нас был кеш или турик?",
              "Еще момент, пришел дилер, готовит стеки. Вспомнил я свои занятия.",
              "Стеки 500/1000 согласовано. Вроде 100",
              "Доставку пусть в районе 17:00"):
        assert not explicit_action(s)
        assert not admit_group(env.s,"operations",STAFF,s,f)
    for s in ("Артём, сделай пересчёт остатков", "уголь заказывать надо, табака тоже",
              "Сможешь найти кальянщика на Авито?", "надо с электриком разобраться диммер поменять",
              "@artem8980 отчет сделал, он на диске закинь пж."):
        assert explicit_action(s)
        assert admit_group(env.s,"operations",STAFF,s,f)
        assert not admit_group(env.s,"strategy",EXPRESS,s,f)
        assert not admit_group(env.s,"dealer",STAFF,s,f)
    assert not admit_group(env.s,"operations",STAFF,"Проверь остатки",Finding(False,""))

def test_owner_can_review_original_work_without_new_mission(env):
    from ops_agent.ai import Finding
    from ops_agent.control_tasks import list_tasks,decide_task
    from test_ops_agent_runtime import STAFF,EXPRESS
    c=Control(env.s,env.st)
    desk=c.tools.domain().staff_v14
    def add(update,chat,role,body):
        n=env.st.create_item(update_id=update,chat_id=chat,message_id=update,source_type=role,text=body,finding=Finding(True,body,"operations"))
        desk.manager.capture(n,Finding(True,body,"operations"),body)
        desk.remember_origin(n,chat,OWNER)
        return n
    a=add(910,STAFF,"operations","Проверь лампы над баром")
    b=add(911,EXPRESS,"strategy","да решили зафризауться")
    env.st.conn.commit()
    cards={x["id"]:x for x in list_tasks(c)}
    assert cards[str(a)]["bucket"]=="review" and cards[str(a)]["can_start"]
    assert cards[str(b)]["bucket"]=="review" and not cards[str(b)]["can_start"]
    assert not c.decisions()["native"]
    assert c.decisions()["review_count"]==2
    with pytest.raises(Rejected):
        decide_task(c,{"id":str(a),"binding":"stale","action":"u:201"})
    with pytest.raises(Rejected):
        decide_task(c,{"id":str(b),"binding":cards[str(b)]["binding"],"action":"u:201"})
    result=decide_task(c,{"id":str(a),"binding":cards[str(a)]["binding"],"action":"u:201"})
    assert result["status"]=="approved" and desk.task(a)["user_id"]==201
    assert env.st.get_item(a)["status"]=="approved"
    with pytest.raises(Rejected):
        decide_task(c,{"id":str(a),"binding":cards[str(a)]["binding"],"action":"u:201"})
    assert decide_task(c,{"id":str(b),"binding":cards[str(b)]["binding"],"action":"dismiss"})["status"]=="rejected"
    assert c.db.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==2
    assert c.db.execute("SELECT COUNT(*) FROM agent_missions").fetchone()[0]==0

def test_owner_task_api_requires_authenticated_owner_and_rejects_replay(env):
    from ops_agent.ai import Finding
    from test_ops_agent_runtime import STAFF
    c=Control(env.s,env.st)
    desk=c.tools.domain().staff_v14
    body="Проверь холодильник"
    n=env.st.create_item(update_id=912,chat_id=STAFF,message_id=912,source_type="operations",text=body,finding=Finding(True,body,"operations"))
    desk.manager.capture(n,Finding(True,body,"operations"),body)
    desk.remember_origin(n,STAFF,OWNER)
    env.st.conn.commit()
    card=next(x for x in c.section("tasks",{})["items"] if x["id"]==str(n))
    p={"id":str(n),"binding":card["binding"],"action":"dismiss"}
    app=make_app(env.s,TOKEN,ORIGIN)
    assert call(app,"/api/task-decision",p,signed(999))[0].startswith("403")
    assert call(app,"/api/task-decision",p,signed())[0].startswith("200")
    assert call(app,"/api/task-decision",p,signed())[0].startswith("409")
    assert env.st.get_item(n)["status"]=="rejected"


def test_actual_delivered_staff_proposal_decision_uses_original_card(env):
    from ops_agent.ai import Finding
    from ops_agent.control_tasks import list_tasks,decide_task
    from test_ops_agent_runtime import STAFF,drain
    body="Проверить поставку"
    n=env.st.create_item(update_id=913,chat_id=STAFF,message_id=913,source_type="operations",text=body,finding=Finding(True,body,"operations"))
    env.a.staff_v14.remember_origin(n,STAFF,OWNER)
    env.a.manager.capture(n,Finding(True,body,"operations"),body)
    assert env.a.dialogue.suggest(item_id=n,role="operations",chat_id=STAFF,message_id=913,text=body,finding=Finding(True,body,"operations"))
    env.st.conn.commit()
    drain(env)
    c=Control(env.s,env.st)
    card=next(x for x in list_tasks(c) if x["id"]==str(n))
    assert card["bucket"]=="proposals" and card["can_start"]
    assert c.decisions()["native"][0]["action"]=="task_review"
    original=c.db.execute("SELECT outgoing_id FROM task_proposals WHERE item_id=?",(n,)).fetchone()[0]
    assert decide_task(c,{"id":str(n),"action":"u:201","binding":card["binding"]})["status"]=="approved"
    assert c.db.execute("SELECT base_id FROM r14_render WHERE kind='card' AND item_id=? AND chat_id=?",(n,STAFF)).fetchone()[0]==original
    assert c.db.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]==1
    assert c.tools.domain().staff_v14.task(n)["user_id"]==201
    assert not c.decisions()["native"]


def test_question_acknowledgement_is_owner_only_audited_and_revision_bound(env):
    c=Control(env.s,env.st)
    p={"tid":130,"title":"BUTTON & MORE!","revision":2}
    with c.db:
        jid=c.db.execute("INSERT INTO jc_jobs(kind,state,payload) VALUES('rating','blocked',?)",(json.dumps(p),)).lastrowid
    card=c.decisions()["native"][0]
    assert card["id"]==str(jid) and card["question_revision"]=="0"
    body={"question_key":card["question_key"],"revision":card["question_revision"],"action":"resolve"}
    app=make_app(env.s,TOKEN,ORIGIN)
    assert call(app,"/api/question-decision",body,signed(999))[0].startswith("403")
    assert call(app,"/api/question-decision",{**body,"question_key":"rating:1:"+"0"*64},signed())[0].startswith("409")
    assert call(app,"/api/question-decision",body,signed())[0].startswith("200")
    assert call(app,"/api/question-decision",body,signed())[0].startswith("409")
    d=c.decisions()
    assert d["native_count"]==0 and d["resolved_count"]==1
    old=d["resolved_questions"][0]
    assert old["source_current"] and old["resolved_by"]==str(OWNER) and old["resolved_at"]
    assert c.db.execute("SELECT state,payload FROM jc_jobs WHERE id=?",(jid,)).fetchone()[:]==("blocked",json.dumps(p))
    reopen={"question_key":old["question_key"],"revision":old["question_revision"],"action":"reopen"}
    assert call(app,"/api/question-decision",reopen,signed())[0].startswith("200")
    d=c.decisions()
    assert d["native_count"]==1 and d["resolved_count"]==0
    new=d["native"][0]
    assert new["question_revision"]!=body["revision"]
    assert call(app,"/api/question-decision",{**body,"revision":new["question_revision"]},signed())[0].startswith("200")
    # New evidence is visible, the old acknowledgement stays in the archive.
    with c.db:
        c.db.execute("UPDATE jc_jobs SET payload=? WHERE id=?",(json.dumps({**p,"revision":3}),jid))
    d=c.decisions()
    assert d["native_count"]==1 and d["resolved_count"]==1
    assert not d["resolved_questions"][0]["source_current"]
    assert d["native"][0]["question_key"]!=old["question_key"]
    assert c.db.execute("SELECT COUNT(*) FROM control_question_events").fetchone()[0]==3
    assert c.db.execute("SELECT COUNT(*) FROM jc_rating_work").fetchone()[0]==0


def test_acknowledgement_of_staff_proposal_does_not_execute_or_reject_task(env):
    from ops_agent.ai import Finding
    from test_ops_agent_runtime import STAFF,drain
    body="Проверить поставку"
    n=env.st.create_item(update_id=914,chat_id=STAFF,message_id=914,source_type="operations",text=body,finding=Finding(True,body,"operations"))
    env.a.staff_v14.remember_origin(n,STAFF,OWNER)
    env.a.manager.capture(n,Finding(True,body,"operations"),body)
    assert env.a.dialogue.suggest(item_id=n,role="operations",chat_id=STAFF,message_id=914,text=body,finding=Finding(True,body,"operations"))
    env.st.conn.commit()
    drain(env)
    c=Control(env.s,env.st)
    card=c.decisions()["native"][0]
    assert card["section"]=="tasks" and card["id"]==str(n)
    app=make_app(env.s,TOKEN,ORIGIN)
    p={"question_key":card["question_key"],"revision":card["question_revision"],"action":"resolve"}
    assert call(app,"/api/question-decision",p,signed())[0].startswith("200")
    assert c.decisions()["native_count"]==0
    assert env.st.get_item(n)["status"]=="pending"
    assert c.db.execute("SELECT COUNT(*) FROM agent_missions").fetchone()[0]==0


def test_shared_supply_forecast_preserves_cache_coverage_and_calendar(monkeypatch):
    from datetime import date
    from types import SimpleNamespace
    from ops_agent import control_supply
    class DB:
        def close(self): pass
    policy={"suppliers":{"metro":{"name":"METRO","minimum_rub":10000}},
            "routing_review":{"named_candidates":{"metro":["Корона"]}},
            "off_ledger_items":{"Rioba":"только по запросу"}}
    d=SimpleNamespace(path="readonly.sqlite",org="club",audit_config=lambda:{"supply_policy":policy})
    monkeypatch.setattr("ops_agent.iiko_analytics.open_readonly",lambda path:DB())
    def latest(db,org,job):
        if job=="catalog":
            return ({"products":[]}, "catalog-stamp","slot")
        if job=="directory":
            return ({"suppliers":[{"id":"s","name":"METRO"}]}, "directory-stamp","slot")
        raise AssertionError(job)
    calls=[]
    def day_rows(db,org,job,start,end):
        calls.append((job,start,end))
        return ([],(end-start).days)
    monkeypatch.setattr("ops_agent.iiko_analytics.latest",latest)
    monkeypatch.setattr("ops_agent.iiko_analytics.day_rows",day_rows)
    captured={}
    def plan(stock,catalog,sales,invoices,received_policy,today,covered,past,future):
        captured.update(stock=stock,catalog=catalog,sales=sales,invoices=invoices,
                        policy=received_policy,today=today,covered=covered,past=past,future=future)
        return {"forecast":[],"baskets":[],"coverage":{"7":7,"30":30,"90":90},
                "horizon_days":7,"method":"synthetic","order_submission":False}
    monkeypatch.setattr(control_supply,"plan_supply",plan)
    today=date(2026,12,13)
    stock={"items":[],"stock_at":"stock-stamp","catalog_at":"catalog-stamp","coverage":"fresh"}
    calendar={"truncated":False,"items":[
        {"started_at":"2026-12-01T19:00:00+03:00","status":"INACTIVE"},
        {"started_at":"2026-12-20T19:00:00+03:00","status":"ACTIVE"}]}
    result=control_supply.build_supply_forecast(d,stock,calendar,today)
    assert captured["covered"]=={7:7,30:30,90:90}
    assert captured["past"]=={date(2026,12,1)}
    assert captured["future"]=={date(2026,12,20)}
    assert captured["catalog"]["suppliers"]==[{"id":"s","name":"METRO"}]
    assert len(calls)==4 and result["calendar_available"] is True
    assert result["stock_at"]=="stock-stamp" and result["catalog_at"]=="catalog-stamp"
    assert result["suppliers"]==policy["suppliers"] and result["off_ledger_items"]==policy["off_ledger_items"]
    baseline=control_supply.build_supply_forecast(d,stock,None,today)
    assert baseline["calendar_available"] is False
    assert captured["past"] is None and captured["future"] is None
