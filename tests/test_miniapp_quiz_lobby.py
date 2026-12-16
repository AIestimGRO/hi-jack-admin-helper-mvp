from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from fastapi.testclient import TestClient
from app.db import init_db,transaction
from app.jackside_multi_issue import create_issue_multi,ensure_multi_issue_schema
from app.services.jackside_issues import ensure_issue_campaign
from app.miniapp_bridge import build_bridge


def test_native_lobby_uses_modern_featured_issue_without_mutation(tmp_path,monkeypatch):
    path=tmp_path/"lobby.sqlite"
    init_db(path)
    ensure_multi_issue_schema(path)
    now=datetime.now(ZoneInfo("Europe/Moscow"))
    start=now+timedelta(days=2)
    with transaction(path) as db:
        client_id=db.execute("INSERT INTO clients(telegram_user_id) VALUES('123456')").lastrowid
        db.execute("""INSERT INTO member_accounts(client_id,email,email_normalized,password_hash,email_verified_at)
            VALUES(?,?,?,?,CURRENT_TIMESTAMP)""",(client_id,"test@example.invalid","test@example.invalid","synthetic"))
        for title,when,state in [("Draft",now+timedelta(days=1),"draft"),("Next",start,"scheduled"),("Later",start+timedelta(days=1),"scheduled")]:
            issue=create_issue_multi(db,issue_date_value=when.date(),starts_at=when,title=title)
            campaign=ensure_issue_campaign(db,issue=issue)
            db.execute("UPDATE quiz_campaigns SET is_active=1 WHERE id=?",(campaign["id"],))
            db.execute("UPDATE jackside_issues SET status=? WHERE id=?",(state,issue["id"]))
        before={table:db.execute("SELECT COUNT(*) FROM "+table).fetchone()[0] for table in (
            "clients","member_accounts","quiz_attempts","quiz_submissions","jackcoin_ledger")}
    token="r"*40
    instance="synthetic-source-v1"
    for k,v in {"HJC_MINIAPP_BRIDGE_ENABLED":"true","HJC_MINIAPP_BRIDGE_TOKEN":token,
        "HJC_MINIAPP_BRIDGE_INSTANCE":instance,"HJC_MINIAPP_BRIDGE_HOSTS":"testserver",
        "HJC_MINIAPP_QUIZ_LOBBY_ENABLED":"true"}.items():
        monkeypatch.setenv(k,v)
    client=TestClient(build_bridge(path))
    url="/api/miniapp-bridge/v1/quiz-lobby"
    data={"client_id":client_id,"telegram_id":"123456","source_instance":instance}
    auth={"Authorization":"Bearer "+token}
    assert client.post(url,json=data).status_code==401
    result=client.post(url,json=data,headers=auth)
    assert result.status_code==200,result.text
    issue=result.json()["issue"]
    assert issue["title"]=="Next"
    assert issue["status"]=="scheduled"
    assert issue["participation"]=="not_started"
    assert set(issue)=={"id","title","campaign_code","campaign_version","status","starts_at","ends_at","main_question_count","participation"}
    assert client.post(url,json={**data,"client_id":client_id+1},headers=auth).status_code==404
    with transaction(path) as db:
        assert {table:db.execute("SELECT COUNT(*) FROM "+table).fetchone()[0] for table in before}==before
    monkeypatch.setenv("HJC_MINIAPP_QUIZ_LOBBY_ENABLED","false")
    assert client.post(url,json=data,headers=auth).status_code==404
