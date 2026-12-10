import sqlite3

from fastapi.testclient import TestClient

from app.miniapp_bridge import build_bridge


def test_growth_observations_are_readonly_and_keep_legacy_rewards_separate(tmp_path, monkeypatch):
    path=tmp_path/"growth.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE clients(id INTEGER,telegram_user_id TEXT);
        CREATE TABLE member_accounts(client_id INTEGER,is_active INTEGER,email_verified_at TEXT);
        CREATE TABLE referral_qualification_progress(referrer_client_id INTEGER,invited_client_id INTEGER,
            created_at TEXT,qualified_at TEXT);
        CREATE TABLE quiz_submissions(client_id INTEGER,main_round_completed INTEGER,max_correct_count INTEGER,
            is_duplicate INTEGER,timed_out INTEGER,created_at TEXT);
        INSERT INTO clients VALUES(1,'123456'),(2,'999999');
        INSERT INTO member_accounts VALUES(1,1,'verified'),(2,1,'verified');
        INSERT INTO referral_qualification_progress VALUES
            (1,2,'2026-12-01 10:00:00',NULL),
            (1,3,'2026-12-01 10:00:00','2026-12-05 10:00:00'),
            (1,4,'2026-12-01 10:00:00',NULL),
            (1,5,'2026-12-01 10:00:00',NULL),
            (2,6,'2026-12-01 10:00:00',NULL);
        INSERT INTO quiz_submissions VALUES
            (2,1,5,0,0,'2026-12-02 10:00:00'),
            (2,1,5,0,0,'2026-12-03 10:00:00'),
            (3,1,5,0,0,'2026-11-30 10:00:00'),
            (3,1,5,0,0,'2026-12-02 10:00:00'),
            (4,1,5,1,0,'2026-12-02 10:00:00'),
            (5,1,5,0,0,'2026-12-01 10:00:00'),
            (6,1,5,0,0,'2026-12-02 10:00:00');
        """)
    before=path.read_bytes()
    token="x"*40
    instance="synthetic-source-v1"
    for k,v in {"HJC_MINIAPP_BRIDGE_ENABLED":"true","HJC_MINIAPP_BRIDGE_TOKEN":token,
                "HJC_MINIAPP_BRIDGE_INSTANCE":instance,"HJC_MINIAPP_BRIDGE_HOSTS":"testserver"}.items():
        monkeypatch.setenv(k,v)
    client=TestClient(build_bridge(path))
    url="/api/miniapp-bridge/v1/growth-summary"
    data={"client_id":1,"telegram_id":"123456","source_instance":instance}
    auth={"Authorization":"Bearer "+token}
    assert client.post(url,json=data).status_code==401
    result=client.post(url,json=data,headers=auth)
    assert result.status_code==200
    assert result.json()["attributed_direct"]==4
    assert result.json()["legacy_qualified"]==1
    assert result.json()["observed_first_completion_after_attribution"]==1
    assert result.json()["observed_completion_at_or_before_attribution"]==2
    assert result.json()["rank_facts"] is None
    assert client.post(url,json={**data,"client_id":2},headers=auth).status_code==404
    assert path.read_bytes()==before
