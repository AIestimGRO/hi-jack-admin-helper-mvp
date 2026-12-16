import sqlite3
from types import SimpleNamespace
from datetime import datetime,timezone,timedelta
from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest
from app.miniapp_bridge import build_bridge
from app.miniapp_link import issue
from app.services.member_accounts import session_token_hash

def test_explicit_member_proof_and_receipt(tmp_path,monkeypatch):
    path=tmp_path/"proof.sqlite"
    secret="synthetic-key"
    member_token="synthetic-session"
    token="link-"+"x"*40
    instance="synthetic-source-v1"
    for k,v in {"HJC_MINIAPP_LINK_ENABLED":"true","HJC_MINIAPP_LINK_TOKEN":token,
        "HJC_MINIAPP_BRIDGE_TOKEN":"read-"+"y"*40,"HJC_MINIAPP_BRIDGE_INSTANCE":instance,
        "HJC_MINIAPP_BRIDGE_HOSTS":"testserver","HJC_MINIAPP_LINK_MEMBER_ORIGIN":"https://testserver"}.items():
        monkeypatch.setenv(k,v)
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE clients(id INTEGER,telegram_user_id TEXT,first_name TEXT,nickname TEXT,
            username TEXT,phone_raw TEXT,phone_full TEXT,phone_local TEXT);
        CREATE TABLE member_accounts(id INTEGER,client_id INTEGER,is_active INTEGER,email_verified_at TEXT,session_version INTEGER);
        CREATE TABLE member_sessions(id INTEGER,account_id INTEGER,token_hash TEXT,session_version INTEGER,
            expires_at TEXT,last_used_at TEXT,revoked_at TEXT,created_at TEXT);
        INSERT INTO clients(id,telegram_user_id) VALUES(1,'123456'),(2,'999999');
        INSERT INTO member_accounts VALUES(11,1,1,'verified',1),(12,2,1,'verified',1);
        """)
        db.execute("INSERT INTO member_sessions VALUES(21,11,?,1,?,CURRENT_TIMESTAMP,NULL,CURRENT_TIMESTAMP)",
            (session_token_hash(secret,member_token),(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()))
    settings=SimpleNamespace(member_portal_enabled=True,secure_cookie=True,secret_key=secret)
    with pytest.raises(HTTPException):
        issue(path,settings,"not-a-session")
    code=issue(path,settings,member_token)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT code_digest FROM miniapp_link_proofs").fetchone()[0]!=code
        before=db.execute("SELECT * FROM clients").fetchall()
    client=TestClient(build_bridge(path))
    url="/api/miniapp-bridge/v1/link-redeem"
    data={"code":code,"telegram_id":"123456","source_instance":instance}
    auth={"Authorization":"Bearer "+token}
    assert client.post(url,json={}).status_code==401
    assert client.post(url,json=data,headers={"Authorization":"Bearer read-"+"y"*40}).status_code==401
    assert client.post(url,json={**data,"telegram_id":"999999"},headers=auth).status_code==404
    res=client.post(url,json=data,headers=auth)
    assert res.status_code==200,res.text
    receipt=res.json()
    assert receipt["client_id"]==1
    assert "code" not in receipt and "account_id" not in receipt
    assert client.post(url,json=data,headers=auth).status_code==404
    check={k:receipt[k] for k in ("proof_id","client_id","telegram_id","source_instance")}
    assert client.post("/api/miniapp-bridge/v1/link-check",json=check,headers=auth).json()==receipt
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT * FROM clients").fetchall()==before
        db.execute("UPDATE member_sessions SET revoked_at=CURRENT_TIMESTAMP")
    assert client.post("/api/miniapp-bridge/v1/link-check",json=check,headers=auth).status_code==404


def test_native_member_page_requires_session_origin_and_csrf(tmp_path,monkeypatch):
    import re
    from fastapi import FastAPI
    from starlette.middleware.sessions import SessionMiddleware
    from app.miniapp_link import install_member_link,PAGE
    from app.services.member_accounts import MEMBER_COOKIE_NAME
    path=tmp_path/"native.sqlite"
    for k,v in {"HJC_MINIAPP_LINK_ENABLED":"true","HJC_MINIAPP_LINK_TOKEN":"l"*40,
        "HJC_MINIAPP_BRIDGE_TOKEN":"r"*40,"HJC_MINIAPP_BRIDGE_INSTANCE":"synthetic-source-v1",
        "HJC_MINIAPP_BRIDGE_HOSTS":"testserver","HJC_MINIAPP_LINK_MEMBER_ORIGIN":"https://testserver"}.items():
        monkeypatch.setenv(k,v)
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE clients(id INTEGER,telegram_user_id TEXT,first_name TEXT,nickname TEXT,
            username TEXT,phone_raw TEXT,phone_full TEXT,phone_local TEXT);
        CREATE TABLE member_accounts(id INTEGER,client_id INTEGER,is_active INTEGER,email_verified_at TEXT,session_version INTEGER);
        CREATE TABLE member_sessions(id INTEGER,account_id INTEGER,token_hash TEXT,session_version INTEGER,
            expires_at TEXT,last_used_at TEXT,revoked_at TEXT,created_at TEXT);
        INSERT INTO clients(id,telegram_user_id) VALUES(1,'123456');
        INSERT INTO member_accounts VALUES(11,1,1,'verified',1);
        """)
        db.execute("INSERT INTO member_sessions VALUES(21,11,?,1,?,CURRENT_TIMESTAMP,NULL,CURRENT_TIMESTAMP)",
            (session_token_hash("synthetic-key","synthetic-member"),(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()))
    app=FastAPI()
    app.state.settings=SimpleNamespace(member_portal_enabled=True,secure_cookie=True,secret_key="synthetic-key",db_path=path)
    app.add_middleware(SessionMiddleware,secret_key="test-session-key",https_only=True)
    install_member_link(app)
    client=TestClient(app,base_url="https://testserver")
    assert client.get(PAGE).status_code==403
    client.cookies.set(MEMBER_COOKIE_NAME,"synthetic-member")
    form=client.get(PAGE)
    assert form.status_code==200
    csrf=re.search(r"name='csrf_token' value='([^']+)'",form.text).group(1)
    assert client.post(PAGE,data={"csrf_token":csrf},headers={"Origin":"https://evil.invalid"}).status_code==403
    form=client.get(PAGE)
    csrf=re.search(r"name='csrf_token' value='([^']+)'",form.text).group(1)
    result=client.post(PAGE,data={"csrf_token":csrf},headers={"Origin":"https://testserver"})
    assert result.status_code==200,result.text
    assert result.headers["cache-control"]=="no-store"
    assert re.search(r"<code>[A-Za-z0-9_-]{43}</code>",result.text)
    assert client.post(PAGE,data={"csrf_token":csrf},headers={"Origin":"https://testserver"}).status_code==403

def test_missing_legacy_proof_table_is_unavailable(tmp_path,monkeypatch):
    import uuid
    path=tmp_path/"empty.sqlite"
    with sqlite3.connect(path):
        pass
    for k,v in {"HJC_MINIAPP_LINK_ENABLED":"true","HJC_MINIAPP_LINK_TOKEN":"l"*40,
        "HJC_MINIAPP_BRIDGE_TOKEN":"r"*40,"HJC_MINIAPP_BRIDGE_INSTANCE":"synthetic-source-v1",
        "HJC_MINIAPP_BRIDGE_HOSTS":"testserver","HJC_MINIAPP_LINK_MEMBER_ORIGIN":"https://testserver"}.items():
        monkeypatch.setenv(k,v)
    client=TestClient(build_bridge(path))
    res=client.post("/api/miniapp-bridge/v1/link-check",headers={"Authorization":"Bearer "+"l"*40},
        json={"proof_id":str(uuid.uuid4()),"client_id":1,"telegram_id":"123456","source_instance":"synthetic-source-v1"})
    assert res.status_code==404
