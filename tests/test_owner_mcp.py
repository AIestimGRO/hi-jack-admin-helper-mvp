"""Local HTTP and signed access-token tests; no production data or network IdP."""
from contextlib import closing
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
        self.settings = Settings(1, frozenset({-1}), database_path=self.path, sending_enabled=True)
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
            assert names == {"jack_list_missions", "jack_get_mission", "jack_read_knowledge",
                             "jack_search_knowledge", "jack_open_tasks", "jack_task_snapshot",
                             "jack_tournaments", "jack_tournament_details", "jack_rating_jobs",
                             "jack_rating_publication", "jack_iiko_stock", "jack_supply_plan",
                             "jack_sales_period"}
            args = {"name": "jack_read_knowledge", "arguments": {"key": "sample_rule"}}
            result = rpc("tools/call", args, token).json()["result"]
            assert not result.get("isError")
            assert "Synthetic rule only" in json.dumps(result)
            for unauthorized in (self.token(sub="staff"), self.token(scope=f"{CONNECT} mission:read")):
                blocked = rpc("tools/call", args, unauthorized).json()["result"]
                assert blocked.get("isError")
                assert "Synthetic rule only" not in json.dumps(blocked)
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
            with closing(Store(self.path).conn) as db:
                db.execute("UPDATE owner_adapter_bindings SET active=0")
                db.commit()
            blocked = rpc("tools/call", args, token).json()["result"]
            assert blocked.get("isError")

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
