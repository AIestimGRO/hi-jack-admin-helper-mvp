"""Real CONTROL WSGI, SQLite, signed Telegram sessions and the owner core."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import json
import sqlite3
import time

import pytest

from ops_agent.control_app import Control, make_app
from ops_agent.core import Settings, Store
from ops_agent.owner_core import CoreRejected, OwnerCore, VerifiedIdentity
from test_ops_control_app import OWNER, TOKEN, ORIGIN, signed, call


def test_control_exposes_link_state_only_after_fresh_telegram_authentication(tmp_path):
    s = Settings(OWNER, frozenset({-1}), database_path=tmp_path / "ops.sqlite")
    Store(s.database_path).conn.close()
    app = make_app(s, TOKEN, ORIGIN)
    status = {"action": "status"}
    for auth, expected in ((None, "401"), (signed(uid=999), "403"),
                           (signed(stamp=int(time.time()) - 310), "401"),
                           (signed().replace("Test", "Other"), "401"),
                           (signed() + "&hash=abc", "401")):
        assert call(app, "/api/owner-link", status, auth)[0].startswith(expected)
    assert call(app, "/api/owner-link", status, signed(), origin="https://invalid.test")[0].startswith("403")
    assert call(app, "/api/owner-link", status, signed(), method="GET")[0].startswith("405")
    result, raw, headers = call(app, "/api/owner-link", status, signed())
    assert result.startswith("200")
    assert json.loads(raw)["data"] == {"state": "unlinked"}
    assert headers["Cache-Control"] == "no-store"


@pytest.fixture
def pair(tmp_path):
    from ops_agent.owner_pairing import challenge
    s = Settings(OWNER, frozenset({-1}), database_path=tmp_path / "ops.sqlite")
    store = Store(s.database_path)
    with closing(store.conn) as db:
        app = make_app(s, TOKEN, ORIGIN)
        now = int(time.time())
        user = VerifiedIdentity("https://id.test", "synthetic-oauth-subject", "chatgpt",
                                "fixture-client", "https://jack.test/mcp", now, now + 800,
                                frozenset({"jack:connect", "mission:read"}))
        auth = signed(extra={"query_id": "first"})
        def post(data, session=auth, expected=200):
            result, raw, _ = call(app, "/api/owner-link", data, session)
            assert result.startswith(str(expected)), (result, raw)
            return json.loads(raw).get("data")
        core = OwnerCore(s, store, lambda _: user)
        def issue(identity=user, token="fixture-access-token"):
            return challenge(OwnerCore(s, store, lambda _: identity), token)
        yield db, core, post, issue, user, auth


def preview(post, proof, **kwargs):
    return post({"action": "preview", "code": proof["code"]}, **kwargs)


def confirm(view):
    return {"action": "confirm", "operation": view["operation"], "ticket": view["ticket"]}


def test_only_exact_verified_request_can_link_and_revoke(pair):
    db, core, post, issue, user, auth = pair
    with pytest.raises(CoreRejected):
        core.list_missions("fixture")
    proof = issue()
    assert proof == issue()
    assert "synthetic-oauth-subject" not in str(proof)
    assert proof["scope"] == "mission:read"
    for other in (replace(user, subject="other"), replace(user, client="other"),
                  replace(user, channel="telegram"), replace(user, expires=int(time.time()) - 1)):
        with pytest.raises(CoreRejected):
            issue(other)
    with pytest.raises(CoreRejected):
        issue(token="competing-token")
    post({"action": "preview", "code": "0000000000000000"}, expected=409)
    view = preview(post, proof)
    assert view["operation"] == "link" and view["scope"] == "mission:read"
    assert view["fingerprint"] == proof["fingerprint"]
    assert db.execute("SELECT COUNT(*) FROM owner_adapter_bindings").fetchone()[0] == 0
    other = signed(extra={"query_id": "second"})
    exact = confirm(view)
    for extra in ({"scope": "mission:create"}, {"owner_id": OWNER}, {"operation": "revoke"},
                  {"ticket": "0"*64}, {"identity": "other"}):
        post({**exact, **extra}, expected=409)
    post(exact, session=other, expected=409)
    result = post(exact)
    assert result["state"] == "active" and result["version"] == 1
    assert post(exact) == result
    assert post({"action": "status"})["state"] == "active"
    assert core.list_missions("fixture") == []
    with pytest.raises(CoreRejected):
        core.read_knowledge("fixture", "private")
    for wrong in (replace(user, client="other"), replace(user, resource="https://bad.test/mcp")):
        with pytest.raises(CoreRejected):
            OwnerCore(core.s, core.store, lambda _: wrong).list_missions("fixture")
    assert json.loads(db.execute("SELECT scopes FROM owner_adapter_bindings").fetchone()[0]) == ["mission:read"]
    post({"action": "preview-revoke"}, expected=409)
    revoke = confirm(post({"action": "preview-revoke"}, session=other))
    assert post(revoke, session=other)["state"] == "revoked"
    assert post(revoke, session=other)["version"] == 2
    post(exact, expected=409)
    with pytest.raises(CoreRejected):
        core.list_missions("fixture")
    with pytest.raises(CoreRejected):
        issue()
    assert [tuple(x) for x in db.execute("SELECT operation, version FROM owner_link_audit ORDER BY version")] == [
        ("link", 1), ("revoke", 2)]
    dump = "\n".join(db.iterdump())
    for private in (auth, "fixture-access-token", "synthetic-oauth-subject", proof["code"], view["ticket"], TOKEN):
        assert private not in dump


def test_expiry_duplicate_preview_and_version_races(pair, monkeypatch):
    db, core, post, issue, user, auth = pair
    proof = issue()
    view = preview(post, proof)
    post({"action": "preview", "code": proof["code"]}, session=signed(extra={"query_id": "rival"}), expected=409)
    now = time.time()
    with monkeypatch.context() as m:
        m.setattr(time, "time", lambda: now + 301)
        post(confirm(view), expected=401)
        preview(post, proof, session=signed(), expected=409)
        with pytest.raises(CoreRejected):
            issue()
    db.execute("INSERT INTO owner_adapter_bindings VALUES (1,'conflict','chatgpt',?, '[]',0,2)", (OWNER,))
    db.commit()
    post(confirm(view), expected=409)
    assert db.execute("SELECT COUNT(*) FROM owner_link_audit").fetchone()[0] == 0


def test_audit_failure_rolls_back_and_concurrent_retry_creates_one_receipt(pair):
    db, core, post, issue, user, auth = pair
    exact = confirm(preview(post, issue()))
    db.execute("CREATE TRIGGER broken BEFORE INSERT ON owner_link_audit BEGIN SELECT RAISE(ABORT,'audit'); END")
    db.commit()
    post(exact, expected=503)
    assert db.execute("SELECT COUNT(*) FROM owner_adapter_bindings").fetchone()[0] == 0
    assert "pairing_audience" not in {r[1] for r in db.execute("PRAGMA table_info(owner_adapter_bindings)")}
    db.execute("DROP TRIGGER broken")
    db.commit()
    with ThreadPoolExecutor(2) as pool:
        a, b = list(pool.map(post, (exact, exact)))
    assert a == b and a["state"] == "active"
    assert db.execute("SELECT COUNT(*) FROM owner_link_audit").fetchone()[0] == 1
    with closing(sqlite3.connect(":memory:")) as copy:
        db.backup(copy)
        assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert copy.execute("SELECT active, version FROM owner_adapter_bindings").fetchone() == (1, 1)


def test_same_mission_version_from_control_and_core(pair, monkeypatch):
    from ops_agent import agent_runtime as runtime
    db, core, post, issue, user, auth = pair
    for target, name, value in ((runtime.models, "enabled", True), (runtime.cap, "enabled", True),
                                (runtime.models, "catalog", {"fast": {}}), (runtime.models, "limit", 10),
                                (runtime, "config_hash", "fixture"), (runtime.workflows, "enabled", False)):
        monkeypatch.setattr(target, name, lambda *args, v=value, **kw: v)
    control = Control(replace(core.s, sending_enabled=True, ai_enabled=True), core.store)
    goal = control.create_mission({"goal": "Сверка поручения", "request_id": "fixture-pair-0001"})
    post(confirm(preview(post, issue())))
    item = control.mission_list()[0]
    assert int(item["id"]) > 2**53
    read = core.get_mission("fixture", goal["id"])
    assert read["id"] == item["id"] and read["status"] == item["status"]
    assert read["version"] == item["version"] and read["revision"] == item["revision"]
    assert db.execute("SELECT COUNT(*) FROM agent_missions").fetchone()[0] == 1


def test_changed_proof_or_binding_never_confirms_a_stale_preview(pair):
    db, core, post, issue, user, auth = pair
    with pytest.raises(CoreRejected):
        issue(replace(user, scopes=frozenset({"jack:connect"})))
    with pytest.raises(CoreRejected):
        issue(replace(user, issued=int(time.time()) + 500))
    with pytest.raises(CoreRejected):
        issue(replace(user, expires=int(time.time()) + 4000))
    view = preview(post, issue())
    db.execute("UPDATE owner_link_pending SET identity_hash='different'")
    db.commit()
    post(confirm(view), expected=409)
    assert db.execute("SELECT COUNT(*) FROM owner_adapter_bindings").fetchone()[0] == 0


def test_a_failed_revoke_is_atomic_and_scope_inflation_fails_closed(pair):
    db, core, post, issue, user, auth = pair
    post(confirm(preview(post, issue())))
    other = signed(extra={"query_id": "revoke-fail"})
    revoke = confirm(post({"action": "preview-revoke"}, session=other))
    db.execute("CREATE TRIGGER broken BEFORE INSERT ON owner_link_audit BEGIN SELECT RAISE(ABORT,'audit'); END")
    db.commit()
    post(revoke, session=other, expected=503)
    assert core.list_missions("fixture") == []
    db.execute("DROP TRIGGER broken")
    db.execute("UPDATE owner_adapter_bindings SET scopes=?", (json.dumps(["mission:read","knowledge:read"]),))
    db.commit()
    with pytest.raises(CoreRejected):
        core.read_knowledge("fixture", "rule")
    post(revoke, session=other, expected=409)
    assert db.execute("SELECT COUNT(*) FROM owner_link_audit").fetchone()[0] == 1


def test_ambiguous_binding_or_missing_receipt_denies_read(pair):
    db, core, post, issue, user, auth = pair
    post(confirm(preview(post, issue())))
    db.execute("""INSERT INTO owner_adapter_bindings(identity_hash,channel,owner_id,scopes,active,version)
                  VALUES('synthetic-other','chatgpt',?, '[]',1,1)""", (OWNER,))
    db.commit()
    with pytest.raises(CoreRejected):
        core.list_missions("fixture")
    db.execute("DELETE FROM owner_adapter_bindings WHERE identity_hash='synthetic-other'")
    db.execute("DELETE FROM owner_link_audit")
    db.commit()
    with pytest.raises(CoreRejected):
        core.list_missions("fixture")


def test_an_orphaned_receipt_denies_a_new_challenge(pair):
    db, core, post, issue, user, auth = pair
    post(confirm(preview(post, issue())))
    db.execute("DELETE FROM owner_adapter_bindings")
    db.commit()
    with pytest.raises(CoreRejected):
        issue()


def test_club_consent_intersects_oauth_and_allows_downgrade_and_revoke(pair, monkeypatch):
    from ops_agent.owner_core import DomainTools
    db, core, post, issue, user, auth = pair
    post(confirm(preview(post, issue())))
    monkeypatch.setattr(DomainTools, "invoke", lambda self, name, args, step: {"name": name})
    full = replace(user, scopes=user.scopes | {"finance:read", "mission:create"})
    reader = OwnerCore(core.s, core.store, lambda _: full)
    with pytest.raises(CoreRejected):
        reader.read_domain("token", "sales_period", {})
    post({"action": "preview-club"}, expected=409)
    session = signed(extra={"query_id": "read-club"})
    view = post({"action": "preview-club"}, session)
    assert view["operation"] == "club"
    assert set(view["scope"].split()) == {"mission:read", "tasks:read", "club:read",
                                         "supply:read", "finance:read", "knowledge:read"}
    post({**confirm(view), "operation": "operate"}, session, 409)
    post({**confirm(view), "scope": "mission:create"}, session, 409)
    post(confirm(view), signed(extra={"query_id": "other"}), 409)
    assert post(confirm(view), session)["version"] == 2
    assert post(confirm(view), session)["version"] == 2
    assert reader.read_domain("token", "sales_period", {}) == {"name": "sales_period"}
    with pytest.raises(CoreRejected):
        core.read_domain("token", "sales_period", {})
    with pytest.raises(CoreRejected):
        reader._binding(reader._identity("token"), "mission:create")
    down = signed(extra={"query_id": "downgrade"})
    v = post({"action": "preview-basic"}, down)
    assert post(confirm(v), down)["scope"] == "mission:read"
    post(confirm(view), session, 409)
    assert core.list_missions("fixture") == []
    with pytest.raises(CoreRejected):
        reader.read_domain("token", "sales_period", {})
    off = signed(extra={"query_id": "revoke"})
    assert post(confirm(post({"action": "preview-revoke"}, off)), off)["state"] == "revoked"
    with pytest.raises(CoreRejected):
        core.list_missions("fixture")
    assert [r[0] for r in db.execute("SELECT operation FROM owner_link_audit ORDER BY version")] == [
        "link", "club", "basic", "revoke"]


def test_operator_requires_fresh_matching_oauth_and_separate_signed_receipt(pair):
    from ops_agent import owner_pairing as p
    db, core, post, issue, user, auth = pair
    post(confirm(preview(post, issue())))
    session = signed(extra={"query_id": "operator"})
    post({"action": "preview-operate"}, session, 409)
    with pytest.raises(CoreRejected):
        p.challenge(core, "token", operation="operate")
    full = replace(user, scopes=user.scopes | set(p.PROFILES["operate"]))
    for who in (replace(full, subject="other"), replace(full, client="other"),
                replace(full, expires=int(time.time()) - 1)):
        with pytest.raises(CoreRejected):
            p.challenge(OwnerCore(core.s, core.store, lambda _: who), "token", operation="operate")
    writer = OwnerCore(core.s, core.store, lambda _: full)
    proof = p.challenge(writer, "write-token", operation="operate")
    post({"action": "preview", "code": proof["code"]}, session, 409)
    view = post({"action": "preview-operate", "code": proof["code"]}, session)
    with pytest.raises(CoreRejected):
        writer._binding(writer._identity("token"), "mission:create")
    assert post(confirm(view), session)["version"] == 2
    writer._binding(writer._identity("token"), "mission:create")
    with pytest.raises(CoreRejected):
        core._binding(core._identity("token"), "mission:create")
    db.execute("UPDATE owner_link_audit SET scope='mission:read' WHERE version=2")
    db.commit()
    with pytest.raises(CoreRejected):
        writer.list_missions("token")
