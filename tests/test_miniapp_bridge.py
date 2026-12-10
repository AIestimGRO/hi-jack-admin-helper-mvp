import sqlite3

from fastapi.testclient import TestClient

from app.miniapp_bridge import build_bridge


def test_read_only_existing_member(tmp_path, monkeypatch):
    path = tmp_path / "source.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE clients(id INTEGER,telegram_user_id TEXT);
        CREATE TABLE member_accounts(client_id INTEGER,is_active INTEGER,email_verified_at TEXT);
        CREATE TABLE jackcoin_ledger(client_id INTEGER,amount INTEGER);
        CREATE TABLE quiz_submissions(client_id INTEGER,main_round_completed INTEGER,
            max_correct_count INTEGER,correct_count INTEGER,is_duplicate INTEGER,timed_out INTEGER);
        INSERT INTO clients VALUES(1,'123456'),(2,'999999');
        INSERT INTO member_accounts VALUES(1,1,'verified'),(2,1,'verified');
        INSERT INTO jackcoin_ledger VALUES(1,100),(1,-25),(2,9999);
        INSERT INTO quiz_submissions VALUES(1,1,5,5,0,0),(1,1,5,3,0,0),
            (1,1,5,5,1,0),(2,1,5,5,0,0),(1,0,5,5,0,0);
        """)
    before = path.read_bytes()
    token = "synthetic-token-" + "x"*32
    instance = "synthetic-source-v1"
    for key,value in {
        "HJC_MINIAPP_BRIDGE_ENABLED":"true","HJC_MINIAPP_BRIDGE_TOKEN":token,
        "HJC_MINIAPP_BRIDGE_INSTANCE":instance,"HJC_MINIAPP_BRIDGE_HOSTS":"testserver",
    }.items():
        monkeypatch.setenv(key,value)
    client=TestClient(build_bridge(path))
    url="/api/miniapp-bridge/v1/member-summary"
    data={"client_id":1,"telegram_id":"123456","source_instance":instance}
    auth={"Authorization":"Bearer "+token}
    assert client.post(url,json=data).status_code==401
    result=client.post(url,json=data,headers=auth)
    assert result.status_code==200
    assert result.json()["jc_balance"]==75
    assert result.json()["recorded_completed_submissions"]==2
    assert result.json()["recorded_perfect_submissions"]==1
    assert result.json()["rank_facts"] is None
    assert result.headers["cache-control"]=="no-store"
    assert client.post(url,json={**data,"client_id":2},headers=auth).status_code==404
    assert client.post(url,json={**data,"source_instance":"different-source-1"},headers=auth).status_code==404
    assert client.post(url,json={**data,"email":"test@example.invalid"},headers=auth).status_code==422
    assert path.read_bytes()==before
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO clients VALUES(3,'123456')")
    assert client.post(url,json=data,headers=auth).status_code==404
    monkeypatch.setenv("HJC_MINIAPP_BRIDGE_ENABLED","false")
    assert client.post(url,json=data,headers=auth).status_code==404
