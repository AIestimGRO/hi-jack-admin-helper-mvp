import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app import miniapp_browser_link as proof
from app.services.member_accounts import session_token_hash


@pytest.fixture
def setup(tmp_path, monkeypatch):
    cfg = {"HJC_MINIAPP_LINK_ENABLED":"true", "HJC_MINIAPP_BROWSER_LINK_ENABLED":"true",
           "HJC_MINIAPP_LINK_TOKEN":"l"*40, "HJC_MINIAPP_BRIDGE_TOKEN":"r"*40,
           "HJC_MINIAPP_BRIDGE_INSTANCE":"synthetic-source-v1", "HJC_MINIAPP_BRIDGE_HOSTS":"testserver",
           "HJC_MINIAPP_LINK_MEMBER_ORIGIN":"https://testserver"}
    for k,v in cfg.items():
        monkeypatch.setenv(k,v)
    path = tmp_path/"browser.sqlite"
    now = datetime.now(timezone.utc)
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE clients(id INTEGER PRIMARY KEY,app_user_id TEXT,telegram_user_id TEXT,
            first_name TEXT,nickname TEXT,username TEXT,phone_raw TEXT,phone_full TEXT,phone_local TEXT);
        CREATE TABLE member_accounts(id INTEGER PRIMARY KEY,client_id INTEGER UNIQUE,is_active INTEGER,
            email_verified_at TEXT,session_version INTEGER);
        CREATE TABLE member_sessions(id INTEGER PRIMARY KEY,account_id INTEGER,token_hash TEXT UNIQUE,
            session_version INTEGER,expires_at TEXT,last_used_at TEXT,revoked_at TEXT,created_at TEXT);
        INSERT INTO clients(id) VALUES(1);
        INSERT INTO clients(id,telegram_user_id,app_user_id) VALUES(2,'123456','legacy-2');
        INSERT INTO member_accounts VALUES(11,1,1,'verified',1),(12,2,1,'verified',1);
        """)
        for idx in (1,2):
            db.execute("INSERT INTO member_sessions VALUES(?,?,?,1,?,CURRENT_TIMESTAMP,NULL,CURRENT_TIMESTAMP)",
                (20+idx,10+idx,session_token_hash("synthetic-key",f"member-{idx}"),(now+timedelta(days=1)).isoformat()))
    settings = SimpleNamespace(member_portal_enabled=True,secure_cookie=True,secret_key="synthetic-key")
    return SimpleNamespace(path=path,settings=settings,instance=cfg["HJC_MINIAPP_BRIDGE_INSTANCE"],target=secrets.token_urlsafe(32))


def issue(s, member="member-1"):
    return proof.issue(s.path,s.settings,member,s.target)


def redeem(s, code, **changes):
    return proof.redeem(s.path, **({"code":code,"target_digest":proof.target_digest(s.target),
                                  "source_instance":s.instance}|changes))


def check(s, receipt, **changes):
    args = {k:receipt[k] for k in ("proof_id","client_id","source_account_id","target_digest","source_instance")}
    return proof.check(s.path,**(args|changes))


def test_browser_member_without_telegram_proof_is_one_use_and_target_bound(setup):
    s=setup
    with sqlite3.connect(s.path) as db:
        before=db.execute("SELECT * FROM clients").fetchall()
        accounts=db.execute("SELECT * FROM member_accounts").fetchall()
    code=issue(s)
    with pytest.raises(HTTPException):
        redeem(s,code,target_digest=proof.target_digest(secrets.token_urlsafe(32)))
    receipt=redeem(s,code)
    assert receipt["schema_version"]==2 and receipt["client_id"]==1 and receipt["source_account_id"]==11
    assert receipt["source_has_telegram"] is False and receipt["source_has_app_user_binding"] is False
    assert check(s,receipt)==receipt
    with pytest.raises(HTTPException):
        redeem(s,code)
    with pytest.raises(HTTPException):
        check(s,receipt,client_id=2)
    with sqlite3.connect(s.path) as db:
        assert db.execute("SELECT * FROM clients").fetchall()==before
        assert db.execute("SELECT * FROM member_accounts").fetchall()==accounts
        row=db.execute("SELECT code_digest,target_digest FROM miniapp_browser_link_proofs").fetchone()
        assert row[0]!=code and row[1]!=s.target
        assert "member-1" not in repr(receipt)


def test_existing_legacy_binding_requires_review_and_change_invalidates(setup):
    s=setup
    receipt=redeem(s,issue(s,"member-2"))
    assert receipt["source_has_telegram"] and receipt["source_has_app_user_binding"]
    assert check(s,receipt)==receipt
    with sqlite3.connect(s.path) as db:
        db.execute("UPDATE clients SET app_user_id='changed' WHERE id=2")
    with pytest.raises(HTTPException):
        check(s,receipt)


def test_revocation_and_session_version_fail_closed(setup):
    s=setup
    code=issue(s)
    with sqlite3.connect(s.path) as db:
        db.execute("UPDATE member_sessions SET revoked_at=CURRENT_TIMESTAMP WHERE id=21")
    with pytest.raises(HTTPException):
        redeem(s,code)
    receipt=redeem(s,issue(s,"member-2"))
    with sqlite3.connect(s.path) as db:
        db.execute("UPDATE member_accounts SET session_version=2 WHERE id=12")
    with pytest.raises(HTTPException):
        check(s,receipt)


def test_fresh_authenticated_session_and_gate_required(setup,monkeypatch):
    s=setup
    with pytest.raises(HTTPException):
        issue(s,"invalid")
    with sqlite3.connect(s.path) as db:
        db.execute("UPDATE member_sessions SET created_at='2000-01-01 00:00:00' WHERE id=21")
    with pytest.raises(HTTPException):
        issue(s)
    monkeypatch.setenv("HJC_MINIAPP_BROWSER_LINK_ENABLED","false")
    with pytest.raises(HTTPException):
        issue(s,"member-2")
    with sqlite3.connect(s.path) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='miniapp_browser_link_proofs'").fetchone()
