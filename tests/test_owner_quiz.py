"""Synthetic SQLite grant, API response substitution, no external traffic."""
from dataclasses import replace
import sqlite3
import time
from types import SimpleNamespace
import pytest

from ops_agent.owner_core import CoreRejected, OwnerCore, VerifiedIdentity
from ops_agent import owner_pairing as p, owner_quiz as q

DRAFT = {"title":"JACK QUIZ","starts_at":"2031-02-02T18:00:00+03:00",
         "main":[{"text":f"Question {i}", "options":["a","b","c","d"],"correct":i} for i in range(4)],
         "final":{"text":"Final","options":["a","b","c","d"],"correct":2}}
SHA = "b"*64
REQ = "quiz_request_123456"
PRE = "quiz_preview_123456"


def confirm(core, op, session):
    proof = p.challenge(core,"ticket",operation=op)
    action = "preview" if op=="link" else "preview-"+op
    stamp = int(time.time())
    view = p.decide(core.db,42,session,stamp,{"action":action,"code":proof["code"]})
    return p.decide(core.db,42,session,stamp,{"action":"confirm","operation":op,"ticket":view["ticket"]})


@pytest.fixture
def owner(monkeypatch):
    for k in ("HJOPS_OWNER_MCP_WRITES","HJOPS_OWNER_QUIZ_ENABLED","HJOPS_AGENT_ENABLED",
              "HJOPS_AGENT_WRITE_ENABLED","HJOPS_OWNER_QUIZ_PUBLISH"):
        monkeypatch.setenv(k,"true")
    monkeypatch.setenv("HJOPS_OWNER_QUIZ_ORIGIN","https://quiz.hijackpoker.ru")
    monkeypatch.setenv("HJOPS_OWNER_QUIZ_TOKEN","synthetic"*5)
    now = int(time.time())
    identity = VerifiedIdentity("https://id.test","subject","chatgpt","client","https://jack.test/mcp",
                                now,now+700,frozenset({"jack:connect",*p.PROFILES["quiz"]}))
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    core = OwnerCore(SimpleNamespace(owner_user_id=42,sending_enabled=True),
                     SimpleNamespace(conn=db),lambda _:identity)
    confirm(core,"link","session-1")
    confirm(core,"operate","session-2")
    calls = []
    def remote(action,body):
        calls.append(action)
        if action == "preview":
            return {"schema_version":1,"sha256":SHA,"terms":{},"payload":body["payload"]}
        assert body["approval"] == SHA
        return {"schema_version":1,"sha256":SHA,"status":"scheduled","campaign":"j-77",
                "starts_at":body["payload"]["starts_at"],"issue_id":77,"created":action=="publish"}
    monkeypatch.setattr(q,"_post",remote)
    yield core,calls,identity
    db.close()


def test_no_implicit_scope_or_self_enrollment(owner, monkeypatch):
    core,calls,identity=owner
    assert "quiz:publish" not in p.PROFILES["operate"]
    with pytest.raises(CoreRejected):
        core.preview_quiz("token",PRE,DRAFT)
    proof = core.request_quiz_access("token")
    assert proof["state"] == "owner_confirmation_required"
    with pytest.raises(CoreRejected):
        core.preview_quiz("token",PRE,DRAFT)
    with pytest.raises(CoreRejected):
        p.decide(core.db,42,"other",int(time.time()),{"action":"preview-operate","code":proof["code"]})
    assert not calls


def test_exact_preview_publication_and_replay(owner):
    core,calls,_=owner
    confirm(core,"quiz","session-3")
    result = core.preview_quiz("token",PRE,DRAFT)
    assert result["payload"] == DRAFT and result["sha256"] == SHA
    for change in (dict(DRAFT,title="different"),dict(DRAFT,starts_at="2031-02-02T19:00:00+03:00")):
        with pytest.raises(CoreRejected):
            core.publish_quiz("token",REQ,PRE,change,SHA)
    with pytest.raises(CoreRejected):
        core.publish_quiz("token",REQ,PRE,DRAFT,"a"*64)
    approved = core.publish_quiz("token",REQ,PRE,DRAFT,SHA)
    assert approved["issue_id"] == 77 and approved["status"] == "scheduled"
    assert core.publish_quiz("token",REQ,PRE,DRAFT,SHA) == {**approved,"created":False}
    with pytest.raises(CoreRejected):
        core.publish_quiz("token",REQ+"2",PRE,DRAFT,SHA)
    assert calls == ["preview","publish","verify"]


def test_denials(owner,monkeypatch):
    core,calls,user = owner
    confirm(core,"quiz","session-3")
    core.preview_quiz("token",PRE,DRAFT)
    for k in ("HJOPS_OWNER_MCP_WRITES","HJOPS_OWNER_QUIZ_ENABLED","HJOPS_AGENT_ENABLED",
              "HJOPS_AGENT_WRITE_ENABLED","HJOPS_OWNER_QUIZ_PUBLISH"):
        with monkeypatch.context() as m:
            m.delenv(k)
            with pytest.raises(CoreRejected):
                core.publish_quiz("token",REQ,PRE,DRAFT,SHA)
    for claim in (replace(user,client="other"),replace(user,subject="other"),
                  replace(user,scopes=user.scopes-{"quiz:publish"}),replace(user,expires=user.issued+901)):
        core.verify=lambda _:claim
        with pytest.raises(CoreRejected):
            core.publish_quiz("token",REQ,PRE,DRAFT,SHA)
    core.verify=lambda _:user
    core.db.execute("UPDATE owner_quiz_previews SET expires=0")
    core.db.commit()
    with pytest.raises(CoreRejected):
        core.publish_quiz("token",REQ,PRE,DRAFT,SHA)
    assert calls == ["preview"]


def test_changed_response_fails_closed(owner,monkeypatch):
    core,calls,_ = owner
    confirm(core,"quiz","session-3")
    core.preview_quiz("token",PRE,DRAFT)
    monkeypatch.setattr(q,"_post",lambda *a: {"schema_version":1,"sha256":SHA,
        "issue_id":1,"campaign":"new","starts_at":DRAFT["starts_at"],"created":True,"status":"draft"})
    with pytest.raises(CoreRejected):
        core.publish_quiz("token",REQ,PRE,DRAFT,SHA)
    row=core.db.execute("SELECT response FROM owner_quiz_previews").fetchone()
    assert row["response"] is None


def test_foreign_origin_and_revocation(owner,monkeypatch):
    core,calls,_ = owner
    confirm(core,"quiz","session-3")
    with monkeypatch.context() as m:
        m.setenv("HJOPS_OWNER_QUIZ_ORIGIN","https://quiz.hijackpoker.ru@invalid.test")
        with pytest.raises(CoreRejected):
            core.preview_quiz("token",PRE,DRAFT)
    core.preview_quiz("token",PRE,DRAFT)
    session,stamp="session-4",int(time.time())
    view=p.decide(core.db,42,session,stamp,{"action":"preview-revoke"})
    p.decide(core.db,42,session,stamp,{"action":"confirm","operation":"revoke","ticket":view["ticket"]})
    with pytest.raises(CoreRejected):
        core.publish_quiz("token",REQ,PRE,DRAFT,SHA)
    assert calls == ["preview"]
