"""Local HTTP and signed access-token tests; no production data or network IdP."""
from contextlib import ExitStack, closing
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

pytest.importorskip("mcp")
from ops_agent.core import Settings, Store  # noqa: E402
from ops_agent.owner_core import SCOPES, VerifiedIdentity, identity_hash, OwnerCore, CoreRejected  # noqa: E402
from ops_agent.manager import Manager  # noqa: E402
from ops_agent.owner_mcp import CONNECT, OAuthConfig, JWTVerifier, build_app  # noqa: E402

ISSUER = "https://issuer.example.test"
RESOURCE = "https://jack.example.test/mcp"
CLIENT = "synthetic-client"


class OwnerMCPTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "ops.sqlite"
        self.settings = Settings(1, frozenset({-1}), database_path=self.path, sending_enabled=True, ai_enabled=True)
        store = Store(self.path)
        with closing(store.conn) as db:
            Manager(self.settings, store)
            OwnerCore(self.settings, store, lambda _: None)
            db.execute("INSERT INTO owner_adapter_bindings(identity_hash,channel,owner_id,scopes,active,version) VALUES(?,?,?,?,1,1)",
                       (identity_hash(VerifiedIdentity(ISSUER, "owner", "chatgpt")), "chatgpt", 1,
                        json.dumps(sorted(SCOPES))))
            db.execute("INSERT INTO knowledge(key,value,approved_by) VALUES(?,?,?)",
                       ("sample_rule", "Synthetic rule only", 1))
            db.commit()
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = self.key.public_key().public_bytes(serialization.Encoding.PEM,
                                                    serialization.PublicFormat.SubjectPublicKeyInfo)
        self.config = OAuthConfig(ISSUER, RESOURCE, public, frozenset({CLIENT}))

    def token(self, *, typ="at+jwt", signing_key=None, **changes):
        now = int(time.time())
        payload = {"iss": ISSUER, "aud": RESOURCE, "sub": "owner", "client_id": CLIENT,
                   "iat": now, "exp": now + 300, "jti": "synthetic-token",
                   "scope": f"{CONNECT} mission:read knowledge:read"}
        payload.update(changes)
        return jwt.encode(payload, signing_key or self.key, algorithm="RS256", headers={"typ": typ})

    def test_strict_access_token_verification(self):
        v = JWTVerifier(self.config)
        assert v.identity(self.token()).subject == "owner"
        for token in (self.token(aud="https://other.example.test"), self.token(aud=[RESOURCE, "https://other.example.test"]),
                      self.token(iss="https://other.example.test"),
                      self.token(exp=int(time.time()) - 1), self.token(nbf=int(time.time()) + 600),
                      self.token(client_id="foreign-client"), self.token(typ="JWT"),
                      self.token(scope="mission:read"), self.token(signing_key=rsa.generate_private_key(
                          public_exponent=65537, key_size=2048))):
            with pytest.raises(ValueError):
                v.identity(token)

    def test_signed_provider_scope_array_is_exact_not_union(self):
        v = JWTVerifier(self.config)
        original = self.token()
        payload = jwt.decode(original, options={"verify_signature": False})
        def signed(**claims):
            p = dict(payload)
            del p["scope"]
            p.update(claims)
            return jwt.encode(p, self.key, algorithm="RS256", headers={"typ": "at+jwt"})
        exact = [CONNECT, "mission:read", "knowledge:read"]
        assert v.decode(signed(scp=exact))[1] == frozenset(exact)
        assert v.decode(signed(scp=exact, scope=" ".join(exact)))[1] == frozenset(exact)
        for claims in ({}, {"scp": []}, {"scp": CONNECT}, {"scp": [CONNECT, 1]},
                       {"scp": [CONNECT, "mission:read knowledge:read"]},
                       {"scp": [CONNECT, CONNECT]}, {"scp": ["mission:read"]},
                       {"scp": exact, "scope": CONNECT}, {"scp": exact, "scope": None},
                       {"scp": exact, "aud": "https://foreign.example.test"}):
            with pytest.raises(CoreRejected):
                v.decode(signed(**claims))

    def test_http_discovery_and_owner_only_read(self):
        app = build_app(self.settings, self.config)
        with TestClient(app, base_url="https://jack.example.test") as client:
            metadata = client.get("/.well-known/oauth-protected-resource/mcp")
            assert metadata.status_code == 200
            assert metadata.json()["resource"] == RESOURCE
            headers = {"Accept": "application/json, text/event-stream",
                       "MCP-Protocol-Version": "2025-11-25"}

            def rpc(method, params=None, token=None):
                h = dict(headers)
                if token:
                    h["Authorization"] = "Bearer " + token
                return client.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1,
                                                           "method": method, "params": params or {}})

            init = {"protocolVersion": "2025-11-25", "capabilities": {},
                    "clientInfo": {"name": "fixture", "version": "1"}}
            assert rpc("initialize", init).status_code == 401
            token = self.token()
            assert rpc("initialize", init, token).status_code == 200
            listed = rpc("tools/list", token=token)
            assert listed.status_code == 200
            names = {t["name"] for t in listed.json()["result"]["tools"]}
            assert names == {"jack_owner_access", "jack_list_missions", "jack_get_mission", "jack_read_knowledge",
                             "jack_search_knowledge", "jack_open_tasks", "jack_task_snapshot",
                             "jack_price_changes", "jack_compare_sales", "jack_service_health", "jack_release_status", "jack_owner_digest", "jack_reconcile_receipts", "jack_calendar_checks", "jack_qualification_report", "jack_referral_conversion", "jack_player_history", "jack_tournament_desk", "jack_attendance", "jack_iiko_order_lines", "jack_find_player", "jack_registration_list", "jack_iiko_order",
                             "jack_tournaments", "jack_tournament_details", "jack_rating_jobs",
                             "jack_rating_publication", "jack_iiko_stock", "jack_supply_plan",
                             "jack_sales_period", "jack_rating_period", "jack_rating_report",
                             "jack_rating_issues", "jack_rating_player", "jack_preview_resolution",
                             "jack_jackside_summary", "jack_iiko_report"}
            assert all(t["annotations"]["readOnlyHint"] for t in listed.json()["result"]["tools"])
            args = {"name": "jack_read_knowledge", "arguments": {"key": "sample_rule"}}
            result = rpc("tools/call", args, token).json()["result"]
            assert not result.get("isError")
            assert "Synthetic rule only" in json.dumps(result)
            for unauthorized in (self.token(sub="staff"), self.token(scope=f"{CONNECT} mission:read")):
                blocked = rpc("tools/call", args, unauthorized).json()["result"]
                assert blocked.get("isError")
                assert "Synthetic rule only" not in json.dumps(blocked)
            with patch("ops_agent.owner_core.OwnerCore.owner_digest", return_value={"ok":True}) as digest:
                digest_args={"name":"jack_owner_digest","arguments":{"start":"2026-01-01","end":"2026-01-02"}}
                for missing in ("tasks:read","finance:read"):
                    denied=rpc("tools/call",digest_args,self.token(scope=f"{CONNECT} club:read {missing}")).json()["result"]
                    assert denied.get("isError")
                digest.assert_not_called()
                allowed=rpc("tools/call",digest_args,self.token(scope=f"{CONNECT} club:read tasks:read finance:read")).json()["result"]
                assert not allowed.get("isError")
                digest.assert_called_once()
            with patch("ops_agent.owner_core.OwnerCore.owner_workspace") as workspace:
                req={"name":"jack_reconcile_receipts","arguments":dict(tournament_id=2,field="order",value="A",start="2026-01-01",end="2026-01-02")}
                assert rpc("tools/call",req,self.token(scope=f"{CONNECT} club:read")).json()["result"].get("isError")
                workspace.assert_not_called()
            stock_args = {"name": "jack_iiko_stock", "arguments": {"kind": "finance"}}
            supply_token = self.token(scope=f"{CONNECT} supply:read")
            denied = rpc("tools/call", stock_args, supply_token).json()["result"]
            assert denied.get("isError")
            with patch("ops_agent.owner_core.DomainTools.invoke", return_value={"state": "done", "data": {"fixture": True}}) as invoke:
                plan_args = {"name": "jack_supply_plan", "arguments": {}}
                denied = rpc("tools/call", plan_args, token).json()["result"]
                assert denied.get("isError")
                assert not invoke.called
                plan = rpc("tools/call", plan_args, supply_token).json()["result"]
                assert not plan.get("isError")
                invoke.assert_called_once_with("supply_plan", {}, {"actor": 1})
                invoke.reset_mock()
                combined = {"name": "jack_iiko_report", "arguments": {"kind": "finance"}}
                for claim in ("supply:read", "finance:read"):
                    denied = rpc("tools/call", combined, self.token(scope=f"{CONNECT} {claim}")).json()["result"]
                    assert denied.get("isError")
                    assert not invoke.called
                enough = self.token(scope=f"{CONNECT} supply:read finance:read")
                assert not rpc("tools/call", combined, enough).json()["result"].get("isError")
                invoke.assert_called_once_with("iiko_summary", {"kind": "finance"}, {"actor": 1})
            with closing(Store(self.path).conn) as db:
                db.execute("UPDATE owner_adapter_bindings SET active=0")
                db.commit()
            blocked = rpc("tools/call", args, token).json()["result"]
            assert blocked.get("isError")

    def test_explicit_rating_rules_mcp_scope_and_dispatch(self):
        rules = dict(version="fixture-version", tables=3, prize_places=15, knockout_mode="ko",
                     bounty_multiplier=0, rating_multiplier="1.2", reason="Owner confirmed test rules")
        args = dict(request_id="fixture-rule-mcp-0001", tournament_id=51, **rules)
        auth = self.token(scope=f"{CONNECT} rating:prepare")
        low = self.token(scope=f"{CONNECT} club:read")
        def rpc(client, method, params, token):
            response = client.post("/mcp", headers={"Authorization": "Bearer " + token,
                "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"},
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
            assert response.status_code == 200
            return response.json()["result"]
        call = {"name": "jack_recalculate_rating_rules", "arguments": args}
        with TestClient(build_app(self.settings, self.config), base_url="https://jack.example.test") as client:
            names = {t["name"] for t in rpc(client, "tools/list", {}, auth)["tools"]}
            assert "jack_recalculate_rating_rules" not in names
        with TestClient(build_app(self.settings, replace(self.config, writes=True)), base_url="https://jack.example.test") as client:
            names = {t["name"] for t in rpc(client, "tools/list", {}, auth)["tools"]}
            assert "jack_recalculate_rating_rules" in names
            with patch.object(OwnerCore, "rating_action", return_value={"state": "calculating"}) as execute:
                assert rpc(client, "tools/call", call, low).get("isError")
                assert not execute.called
                assert not rpc(client, "tools/call", call, auth).get("isError")
                execute.assert_called_once_with(auth, args["request_id"], 51, "set_rules", rules)

    def test_domain_allowlist_rejects_writes_before_invocation(self):
        store = Store(self.path)
        with closing(store.conn):
            core = OwnerCore(self.settings, store, JWTVerifier(self.config).identity)
            with patch("ops_agent.owner_core.DomainTools.invoke") as invoke:
                for name, args in (("task_create", {}), ("chat_history", {}),
                                   ("iiko_summary", {"kind": "finance"})):
                    with pytest.raises(CoreRejected):
                        core.read_domain(self.token(), name, args)
                assert not invoke.called

    def test_http_create_and_exact_approval_share_mission_store(self):
        from ops_agent import agent_runtime as runtime
        from ops_agent.agent_runtime import MissionDesk

        app = build_app(self.settings, replace(self.config, writes=True))
        auth = self.token(scope=f"{CONNECT} mission:read mission:create mission:decide mission:approve")
        with ExitStack() as stack:
            for target, name, value in (
                (runtime.models, "enabled", True), (runtime.cap, "enabled", True),
                (runtime.models, "catalog", {"fast": {}}), (runtime.models, "limit", 10),
                (runtime, "config_hash", "fixture"), (runtime.workflows, "enabled", False),
                (runtime.models, "write_allowed", True),
            ):
                stack.enter_context(patch.object(target, name, return_value=value))
            client = stack.enter_context(TestClient(app, base_url="https://jack.example.test"))

            def call(name, args, token=auth):
                response = client.post("/mcp", headers={
                    "Authorization": "Bearer " + token,
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "2025-11-25",
                }, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                         "params": {"name": name, "arguments": args}})
                assert response.status_code == 200
                return response.json()["result"]

            def payload(result):
                assert not result.get("isError")
                if "structuredContent" in result:
                    return result["structuredContent"]
                assert len(result["content"]) == 1 and result["content"][0]["type"] == "text"
                return json.loads(result["content"][0]["text"])

            create = {"request_id": "synthetic-http-create-0001", "goal": "Synthetic owner goal"}
            a = call("jack_create_mission", create)
            assert not a.get("isError")
            card = payload(a)
            ident = card["id"]
            replay = call("jack_create_mission", create)
            assert payload(replay)["id"] == ident
            conflict = call("jack_create_mission", {**create, "goal": "Different goal"})
            assert conflict.get("isError")
            store = Store(self.path)
            with closing(store.conn), store.conn:
                desk = MissionDesk(self.settings, store)
                assert desk.row(int(ident))["goal"] == create["goal"]
                assert store.conn.execute("SELECT COUNT(*) FROM agent_missions").fetchone()[0] == 1
                assert store.conn.execute("SELECT COUNT(*) FROM processed_updates").fetchone()[0] == 0
                desk.set(int(ident), "plan", tier="fast")
                desk.propose_tool(desk.row(int(ident)), [], "task_create",
                                  {"assignee": "Synthetic", "summary": "Synthetic task"})
                assert desk.delivered(desk.row(int(ident))) is None
            prompt = payload(call("jack_get_mission", {"id": ident}))
            assert prompt["status"] == "wait_approval"
            action = next(x["action"] for x in prompt["prompt"]["actions"] if ":run:" in x["action"])
            decision = {"request_id": "synthetic-http-approve-001", "id": ident,
                        "expected_version": prompt["version"], "binding": prompt["prompt"]["binding"],
                        "action": action}
            assert call("jack_decide_mission", decision).get("isError")
            low_scope = self.token(scope=f"{CONNECT} mission:read mission:decide")
            assert call("jack_approve_mission", decision, low_scope).get("isError")
            stale = call("jack_approve_mission", {**decision, "expected_version": "stale"})
            assert stale.get("isError")
            approved = call("jack_approve_mission", decision)
            assert not approved.get("isError")
            assert payload(approved)["status"] == "execute"
            assert not call("jack_approve_mission", decision).get("isError")
            with closing(Store(self.path).conn) as db:
                assert db.execute("SELECT COUNT(*) FROM agent_step_approvals").fetchone()[0] == 1
                assert db.execute("SELECT status FROM agent_missions WHERE id=?", (int(ident),)).fetchone()[0] == "execute"

    def test_global_runtime_gate_is_preserved(self):
        store = Store(self.path)
        with closing(store.conn):
            core = OwnerCore(replace(self.settings, sending_enabled=False), store,
                             JWTVerifier(self.config).identity)
            with patch("ops_agent.owner_core.models.enabled", return_value=True), patch(
                    "ops_agent.owner_core.cap.enabled", return_value=True):
                with pytest.raises(CoreRejected, match="core_disabled"):
                    core.create_mission(self.token(), "synthetic-disabled-0001", "Synthetic goal")
            assert store.conn.execute("SELECT COUNT(*) FROM agent_missions").fetchone()[0] == 0

    def test_tunnel_audience_distinct_from_loopback_listener(self):
        resource = "https://tunnel.example.test/v1/mcp/tunnel_" + "a" * 32
        config = replace(self.config, resource=resource)
        app = build_app(self.settings, config, loopback_port=18771)
        with TestClient(app, base_url="http://127.0.0.1:18771") as client:
            for path in ("/.well-known/oauth-protected-resource",
                         "/.well-known/oauth-protected-resource/mcp"):
                meta = client.get(path)
                assert meta.status_code == 200
                assert meta.json()["resource"] == resource
            request = {"jsonrpc": "2.0", "id": 7, "method": "tools/list", "params": {}}
            headers = {"Accept": "application/json, text/event-stream",
                       "MCP-Protocol-Version": "2025-11-25",
                       "Authorization": "Bearer " + self.token(aud=resource)}
            assert client.post("/mcp", headers=headers, json=request).status_code == 200
            assert client.post("/mcp", headers={**headers, "Authorization": "Bearer " + self.token()},
                               json=request).status_code == 401
            assert client.post("/mcp", headers={**headers, "Host": "foreign.example.test"},
                               json=request).status_code >= 400

    def test_control_pairing_over_http_preserves_telegram_mission_and_revocation(self):
        from ops_agent.control_app import make_app
        from test_ops_control_app import signed, call, ORIGIN, TOKEN

        ident = "4611686018427387901"
        with closing(Store(self.path).conn) as db:
            db.execute("DELETE FROM owner_adapter_bindings")
            db.execute("""INSERT INTO agent_missions(id,actor,goal,status,revision,config_hash,budget,created,updated)
                          VALUES(?,1,'Existing mission','verified',7,'fixture',1,100,200)""", (int(ident),))
            db.commit()
        control = make_app(self.settings, TOKEN, ORIGIN)
        owner = signed(uid=1)
        def web(data, auth=owner, path="/api/owner-link"):
            result, raw, _ = call(control, path, data, auth)
            assert result.startswith("200"), (result, raw)
            return json.loads(raw)["data"]
        def consent(view, auth=owner):
            return web({"action": "confirm", "operation": view["operation"], "ticket": view["ticket"]}, auth)
        token = self.token()
        with TestClient(build_app(self.settings, self.config), base_url="https://jack.example.test") as client:
            def rpc(name, args=None, bearer=token):
                result = client.post("/mcp", headers={"Authorization": "Bearer " + bearer,
                    "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": name, "arguments": args or {}}})
                if result.status_code != 200:
                    assert result.status_code in (401, 403)
                    return None
                payload = result.json()["result"]
                if payload.get("isError"):
                    return None
                return payload.get("structuredContent") or json.loads(payload["content"][0]["text"])
            assert rpc("jack_list_missions", bearer=self.token(iss="https://wrong.test")) is None
            assert rpc("jack_list_missions", bearer=self.token(scope=CONNECT)) is None
            proof = rpc("jack_list_missions")
            assert "missions" not in proof and "Existing mission" not in str(proof)
            assert proof["state"] == "owner_confirmation_required"
            assert rpc("jack_get_mission", {"id": ident}) is None
            assert rpc("jack_list_missions", bearer=self.token(sub="other")) is None
            view = web({"action": "preview", "code": proof["code"]})
            assert rpc("jack_get_mission", {"id": ident}) is None
            assert consent(view)["state"] == "active"
            telegram = web({"section": "missions"}, path="/api/view")["items"][0]
            mcp = rpc("jack_list_missions")["missions"][0]
            assert mcp == rpc("jack_get_mission", {"id": ident}, self.token(jti="renewed"))
            for k in ("id", "status", "version", "revision"):
                assert mcp[k] == telegram[k]
            assert mcp["id"] == ident and mcp["revision"] == 7
            assert rpc("jack_read_knowledge", {"key": "sample_rule"}) is None
            assert rpc("jack_get_mission", {"id": ident}, self.token(sub="other")) is None
            club_session = signed(uid=1, extra={"query_id": "club"})
            view = web({"action": "preview-club"}, club_session)
            assert consent(view, club_session)["version"] == 2
            assert "Synthetic rule only" in str(rpc("jack_read_knowledge", {"key": "sample_rule"}))
            low = self.token(scope=f"{CONNECT} mission:read")
            assert rpc("jack_read_knowledge", {"key": "sample_rule"}, low) is None
            assert rpc("jack_get_mission", {"id": ident}) == mcp
            new_session = signed(uid=1, extra={"query_id": "revoke"})
            revoke = web({"action": "preview-revoke"}, new_session)
            assert consent(revoke, new_session)["state"] == "revoked"
            assert rpc("jack_get_mission", {"id": ident}) is None
            assert rpc("jack_list_missions") is None
            assert web({"section": "missions"}, path="/api/view")["items"][0]["version"] == mcp["version"]

    def test_operator_challenge_and_signed_owner_consent_then_downgrade(self):
        from ops_agent.control_app import make_app
        from ops_agent.owner_pairing import PROFILES
        from test_ops_control_app import signed, call, ORIGIN, TOKEN

        with closing(Store(self.path).conn) as db:
            db.execute("DELETE FROM owner_adapter_bindings")
            db.commit()
        control = make_app(self.settings, TOKEN, ORIGIN)

        def post(data, session):
            result, raw, _ = call(control, "/api/owner-link", data, signed(uid=1, extra={"query_id": session}))
            assert result.startswith("200")
            return json.loads(raw)["data"]

        def accept(action, session, **extra):
            view = post(dict(action=action, **extra), session)
            return post(dict(action="confirm", operation=view["operation"], ticket=view["ticket"]), session)

        low = self.token()
        full = self.token(scope=" ".join([CONNECT, *PROFILES["operate"]]))
        for writes in (False, True):
            with TestClient(build_app(self.settings, replace(self.config, writes=writes)),
                            base_url="https://jack.example.test") as client:
                def rpc(name, token, arguments=None):
                    res = client.post("/mcp", headers={"Authorization": "Bearer " + token,
                                      "Accept": "application/json, text/event-stream",
                                      "MCP-Protocol-Version": "2025-11-25"},
                                      json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                            "params": {"name": name, "arguments": arguments or {}}}).json()
                    value = res.get("result")
                    if not value or value.get("isError"):
                        return None
                    return value.get("structuredContent") or json.loads(value["content"][0]["text"])
                listed = client.post("/mcp", headers={"Authorization": "Bearer " + full,
                    "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"},
                    json={"jsonrpc": "2.0", "id": 8, "method": "tools/list", "params": {}}).json()
                schema = {t["name"]: t["annotations"] for t in listed["result"]["tools"]}
                for tool in ("jack_preview_rating_points", "jack_stage_rating_points", "jack_discard_rating_points"):
                    assert (tool in schema) is writes
                    if writes:
                        assert schema[tool]["readOnlyHint"] is (tool == "jack_preview_rating_points")
                if not writes:
                    assert rpc("jack_request_owner_access", full) is None
                    proof = rpc("jack_list_missions", low)
                    assert accept("preview", "link", code=proof["code"])["version"] == 1
                    continue
                assert rpc("jack_request_owner_access", low) is None
                proof = rpc("jack_request_owner_access", full)
                args = dict(key="sample_rule")
                assert not rpc("jack_read_knowledge", full, args)
                assert accept("preview-operate", "operator", code=proof["code"])["version"] == 2
                assert "Synthetic rule only" in str(rpc("jack_read_knowledge", full, args))
                status = rpc("jack_owner_access", full)
                catalog = status["operation_catalog"]
                assert set(catalog) == set(schema)
                assert catalog["jack_publish_rating"]["local_block"] == "rating_writer_not_configured"
                assert catalog["jack_apply_tournament_change"]["local_block"] == "schedule_management_not_configured"
                assert not catalog["jack_read_knowledge"]["missing_permissions"]
                assert status["adapter_checks"]["remote_write_verified"] is False
                low_status = rpc("jack_owner_access", low)
                assert "rating:publish" in low_status["operation_catalog"]["jack_publish_rating"]["missing_permissions"]
                assert low_status["operation_catalog"]["jack_publish_rating"]["local_block"] == "permission_missing"
                assert status["server_writes"] and "rating:publish" in status["effective_permissions"]
                assert "rating:publish" in rpc("jack_owner_access", low)["missing_oauth_permissions"]
                with patch("ops_agent.owner_core.OwnerCore.prepare_tournament", return_value={"queued": True}) as handler:
                    request = dict(request_id="fixture-schedule-00001", day="2026-12-25", title="Fixture")
                    assert not rpc("jack_prepare_tournament", low, request)
                    handler.assert_not_called()
                    assert rpc("jack_prepare_tournament", full, request) == {"queued": True}
                assert accept("preview-basic", "off")["version"] == 3
                assert not rpc("jack_read_knowledge", full, args)
                assert rpc("jack_list_missions", full) == {"missions": []}
