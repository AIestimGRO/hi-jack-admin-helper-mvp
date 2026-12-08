"""Control Mini App authentication, exact approvals and real mission adapter."""
import hashlib
import hmac
import json
import time
from io import BytesIO
from urllib.parse import urlencode

import pytest

from ops_agent.control_app import authenticate, Control, Rejected, make_app, request_key
from test_ops_agent_runtime import env, drain, route, OWNER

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
        with pytest.raises(Rejected) as exc:authenticate(data,TOKEN,OWNER,now=now)
        assert exc.value.status==401
    with pytest.raises(Rejected) as exc:authenticate(signed(999,now),TOKEN,OWNER,now=now)
    assert exc.value.status==403
    with pytest.raises(Rejected):authenticate(signed(True,now),TOKEN,OWNER,now=now)

def test_create_mission_is_idempotent_and_preserves_agent_routing(env):
    c=Control(env.s,env.st)
    p={"goal":"Проверь состояние клуба","request_id":"0123456789abcdef"}
    first=c.create_mission(p)
    assert first["id"]==str(request_key(p["request_id"],"mission"))
    assert first["status"]=="route"
    assert c.create_mission(p)==first
    with pytest.raises(Rejected):c.create_mission({**p,"goal":"Измени турнир"})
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
        with pytest.raises(Rejected):c.decide(tampered)
    assert c.desk.row(ident)["status"]=="wait_model"
    assert c.decide(body)["status"]=="plan"
    with pytest.raises(Rejected):c.decide(body)

def call(app,path,payload=None,auth=None,origin=ORIGIN,method="POST"):
    body=json.dumps(payload or {}).encode()
    env={"PATH_INFO":path,"REQUEST_METHOD":method,"HTTP_ORIGIN":origin,
         "CONTENT_TYPE":"application/json","CONTENT_LENGTH":str(len(body)),"wsgi.input":BytesIO(body)}
    if auth is not None:env["HTTP_AUTHORIZATION"]="tma "+auth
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
    with pytest.raises(Rejected):c.section("unknown",{})
    monkeypatch.setenv("HJOPS_OWNER_CONTROL_ENABLED","false")
    with pytest.raises(Rejected):c.create_mission({"goal":"Проверка","request_id":"0123456789abcdef"})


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
