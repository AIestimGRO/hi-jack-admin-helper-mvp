"""Real OwnerCore schema and real signed test credentials; no network or production."""
import asyncio
import base64
import json
import stat
import socket
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import tempfile
import time
import unittest

import pytest

pytest.importorskip("mcp")
import jwt
import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

from ops_agent.core import Settings, Store
from ops_agent.owner_core import CoreRejected, OwnerCore, identity_hash
from ops_agent.owner_mcp import CONNECT, OAuthConfig, JWTVerifier, build_app
from starlette.testclient import TestClient
from ops_agent.owner_enrollment import BindingAdministration, BindingOperation, install_audit_schema
from ops_agent.owner_enrollment_broker import EnrollmentBroker
from ops_agent.owner_enrollment_admin import build_admin_app
from ops_agent.owner_enrollment_runtime import private_socket, prepare_schema, load_admin_public_key, serve_pair
from ops_agent.owner_enrollment_client import AdminClient, checked_preview, transport


class BindingAdministrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "ops.sqlite"
        self.settings = Settings(1, frozenset({-1}), database_path=self.path)
        self.issuer = "https://issuer.example.test"
        self.resource = "https://jack.example.test/mcp"
        self.client = "synthetic-client"
        self.idp = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.admin = ed25519.Ed25519PrivateKey.generate()
        config = OAuthConfig(self.issuer, self.resource,
                             self.idp.public_key().public_bytes(
                                 serialization.Encoding.PEM,
                                 serialization.PublicFormat.SubjectPublicKeyInfo),
                             frozenset({self.client}))
        self.verifier = JWTVerifier(config)
        self.store = Store(self.path)
        self.db = self.store.conn
        self.addCleanup(self.db.close)
        self.core = OwnerCore(self.settings, self.store, self.verifier.identity)
        install_audit_schema(self.db)
        self.db.commit()
        self.service = BindingAdministration(self.db, 1, self.verifier, self.admin.public_key())
        self.credential = self.token()
        now = int(time.time())
        self.op = BindingOperation("synthetic-request-0001", "register",
                                   identity_hash(self.verifier.identity(self.credential)),
                                   1, self.issuer, self.resource, self.client,
                                   "mission:read", 0, now, now+90)

    def token(self, **changes):
        now = int(time.time())
        payload = dict(iss=self.issuer, aud=self.resource, sub="synthetic-owner",
                       client_id=self.client, iat=now, exp=now+300,
                       jti="synthetic-jti", scope=f"{CONNECT} mission:read")
        payload.update(changes)
        return jwt.encode(payload, self.idp, algorithm="RS256", headers={"typ": "at+jwt"})

    def apply(self, op=None, credential=None, signature=None):
        op = op or self.op
        return self.service.apply(op, signature if signature is not None else self.admin.sign(op.message()),
                                  credential=credential if credential is not None else self.credential)

    def count(self, table):
        return self.db.execute("SELECT COUNT(*) FROM "+table).fetchone()[0]

    def test_real_core_read_only_lifecycle(self):
        with self.assertRaisesRegex(CoreRejected, "owner_binding_required"):
            self.core.list_missions(self.credential)
        a = self.apply()
        self.assertEqual(self.core.list_missions(self.credential), [])
        with self.assertRaisesRegex(CoreRejected, "scope_denied"):
            self.core._binding(self.core._identity(self.credential), "mission:create")
        self.assertEqual(self.apply()["version"], a["version"])
        self.assertTrue(self.apply()["replayed"])
        self.assertEqual(self.count("owner_binding_admin_receipts"), 1)
        revoke = replace(self.op, request_id="synthetic-revoke-0001", action="revoke", expected_version=1)
        with self.assertRaises(CoreRejected):
            self.service.apply(revoke, b"invalid")
        result = self.service.apply(revoke, self.admin.sign(revoke.message()))
        self.assertEqual(result["version"], 2)
        self.assertTrue(self.service.apply(revoke, self.admin.sign(revoke.message()))["replayed"])
        with self.assertRaisesRegex(CoreRejected, "owner_binding_required"):
            self.core.list_missions(self.credential)
        with self.assertRaises(CoreRejected):
            self.apply()
        with self.assertRaises(CoreRejected):
            self.apply(replace(self.op, request_id="synthetic-request-0002"))
        self.assertEqual(self.count("owner_binding_admin_receipts"), 2)

    def test_invalid_signatures_and_identity(self):
        for credential, signature in ((self.credential,b"wrong"), ("invalid",None),
                                      (self.token(sub="other"),None),
                                      (self.token(scope=CONNECT),None),
                                      (self.token(iat=int(time.time())-600),None),
                                      (self.token(aud="https://else.example.test/mcp"),None)):
            with self.subTest(credential_valid=credential==self.credential):
                with self.assertRaises(CoreRejected):
                    self.apply(credential=credential, signature=signature)
        self.assertEqual(self.count("owner_adapter_bindings"), 0)
        self.assertEqual(self.count("owner_binding_admin_receipts"), 0)

    def test_operation_scope_expiry_and_exact_signature(self):
        for op in (replace(self.op, scope="mission:create"),
                   replace(self.op, owner_id=2),
                   replace(self.op, resource="https://else.example.test/mcp"),
                   replace(self.op, expires=self.op.issued),
                   replace(self.op, issued=self.op.issued+3600, expires=self.op.expires+3600),
                   replace(self.op, expected_version=1)):
            with self.subTest(op=op):
                with self.assertRaises(CoreRejected):
                    self.apply(op)
        with self.assertRaises(CoreRejected):
            self.apply(replace(self.op, request_id="synthetic-request-0002"),
                       signature=self.admin.sign(self.op.message()))
        self.assertEqual(self.count("owner_adapter_bindings"), 0)

    def test_conflicting_second_identity_and_request(self):
        self.apply()
        other = self.token(sub="other")
        other_op = replace(self.op, identity=identity_hash(self.verifier.identity(other)))
        with self.assertRaises(CoreRejected):
            self.apply(other_op, other)
        with self.assertRaises(CoreRejected):
            self.apply(replace(other_op, request_id="synthetic-request-0002"), other)
        self.assertEqual(self.count("owner_adapter_bindings"), 1)

    def test_atomic_audit_failure(self):
        self.db.execute("""CREATE TRIGGER fixture_fail_audit BEFORE INSERT ON owner_binding_admin_receipts
                        BEGIN SELECT RAISE(ABORT, 'fixture failure'); END""")
        self.db.commit()
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            self.apply()
        self.assertEqual(self.count("owner_adapter_bindings"), 0)
        self.assertEqual(self.count("owner_binding_admin_receipts"), 0)

    def test_concurrent_exact_replays(self):
        signature = self.admin.sign(self.op.message())
        def apply(_):
            with closing(Store(self.path).conn) as db:
                admin = BindingAdministration(db, 1, self.verifier, self.admin.public_key())
                return admin.apply(self.op, signature, credential=self.credential)
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(apply, range(16)))
        self.assertEqual(sum(not item["replayed"] for item in results), 1)
        self.assertEqual(self.count("owner_adapter_bindings"), 1)
        self.assertEqual(self.count("owner_binding_admin_receipts"), 1)


    def test_http_business_read_before_after_and_revoked(self):
        app = build_app(self.settings, self.verifier.config)
        with TestClient(app, base_url=self.resource.rsplit("/", 1)[0]) as client:
            def read():
                response = client.post("/mcp", headers={
                    "Authorization": "Bearer " + self.credential,
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "2025-11-25",
                }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                         "params": {"name": "jack_list_missions", "arguments": {}}})
                self.assertEqual(response.status_code, 200)
                return response.json()["result"]
            self.assertTrue(read().get("isError"))
            self.apply()
            result = read()
            self.assertFalse(result.get("isError", False))
            self.assertIn("missions", str(result))
            revoke = replace(self.op, request_id="synthetic-revoke-0001", action="revoke", expected_version=1)
            self.service.apply(revoke, self.admin.sign(revoke.message()))
            self.assertTrue(read().get("isError"))


    def test_explicit_mcp_proposal_and_independent_admin_lifecycle(self):
        broker = EnrollmentBroker(self.settings, self.verifier, self.admin.public_key())
        prepare_schema(self.path)
        now = time.time()
        with self.db:
            self.db.execute("""INSERT INTO agent_missions(id,actor,goal,status,config_hash,budget,created,updated)
                               VALUES(17,1,'Synthetic existing mission','verified','fixture',0,?,?)""", (now, now))
            self.db.execute("""INSERT INTO agent_missions(id,actor,goal,status,config_hash,budget,created,updated)
                               VALUES(18,2,'Other actor mission','verified','fixture',0,?,?)""", (now, now))
        app = build_app(self.settings, self.verifier.config, enrollment_broker=broker)
        with TestClient(app, base_url=self.resource.rsplit("/", 1)[0]) as mcp, TestClient(build_admin_app(broker)) as admin:
            def rpc(method, params=None, credential=None):
                response = mcp.post("/mcp", headers={
                    "Authorization": "Bearer " + (credential or self.credential),
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "2025-11-25",
                }, json={"jsonrpc": "2.0", "id": 2, "method": method, "params": params or {}})
                self.assertEqual(response.status_code, 200)
                return response.json()["result"]

            def call(name, credential=None):
                return rpc("tools/call", {"name": name, "arguments": {}}, credential)

            def payload(result):
                self.assertFalse(result.get("isError", False))
                return result.get("structuredContent") or json.loads(result["content"][0]["text"])

            names = {t["name"] for t in rpc("tools/list")["tools"]}
            self.assertEqual(len(names), 14)
            self.assertIn("jack_request_enrollment", names)
            self.assertFalse(any("approve" in name for name in names))
            self.assertTrue(call("jack_list_missions").get("isError"))
            self.assertTrue(call("jack_request_enrollment", self.token(scope=CONNECT)).get("isError"))
            request = payload(call("jack_request_enrollment"))
            self.assertEqual(request["status"], "awaiting_independent_approval")
            self.assertEqual(request, payload(call("jack_request_enrollment")))
            rid = request["request_id"]
            self.assertEqual(self.count("owner_adapter_bindings"), 0)
            self.assertTrue(call("jack_list_missions").get("isError"))
            preview = admin.post("/v1/enrollment/preview", json={"request_id": rid})
            self.assertEqual(preview.status_code, 200)
            p = preview.json()
            self.assertEqual(p["fingerprint"], request["fingerprint"])
            self.assertNotIn(self.credential, preview.text)
            self.assertNotIn(self.credential, repr(broker.pending))
            self.assertEqual(p["operation"]["scope"], "mission:read")
            self.assertEqual(p["operation"]["expected_version"], 0)
            self.assertEqual(p["operation"]["owner_id"], 1)
            msg = base64.b64decode(p["signature_message"])
            wrong = ed25519.Ed25519PrivateKey.generate().sign(msg)
            self.assertEqual(admin.post("/v1/enrollment/approve", json={
                "request_id": rid, "signature": base64.b64encode(wrong).decode()}).status_code, 409)
            self.assertEqual(self.count("owner_adapter_bindings"), 0)
            signature = base64.b64encode(self.admin.sign(msg)).decode()
            self.assertEqual(admin.post("/v1/enrollment/approve", json={
                "request_id": rid, "signature": signature}, headers={"Origin": "https://example.test"}).status_code, 409)
            self.assertEqual(admin.post("/v1/enrollment/approve", json={
                "request_id": rid, "signature": signature, "credential": self.credential}).status_code, 409)
            operator = AdminClient(admin)
            self.assertEqual(operator.preview(rid), p)
            with self.assertRaises(ValueError):
                checked_preview({**p, "fingerprint": "0"*64}, rid)
            independently_known = identity_hash(self.verifier.identity(self.credential))
            with self.assertRaises(ValueError):
                operator.submit(rid, request["fingerprint"], "0"*64, self.admin.sign(msg))
            self.assertEqual(self.count("owner_adapter_bindings"), 0)
            receipt = operator.submit(rid, request["fingerprint"], independently_known, self.admin.sign(msg))
            self.assertEqual(receipt["version"], 1)
            self.assertEqual(receipt["fingerprint"], request["fingerprint"])
            self.assertEqual(len(broker.pending), 0)
            self.assertEqual(self.count("owner_adapter_bindings"), 1)
            self.assertEqual(self.count("owner_binding_admin_receipts"), 1)
            missions = payload(call("jack_list_missions"))["missions"]
            self.assertEqual([m["id"] for m in missions], ["17"])
            self.assertEqual(missions, self.core.list_missions(self.credential))
            self.assertTrue(call("jack_list_missions", self.token(sub="other")).get("isError"))
            # Reconciliation works even after the volatile broker restarts.
            fresh = EnrollmentBroker(self.settings, self.verifier, self.admin.public_key())
            self.assertEqual(fresh.receipt(rid)["fingerprint"], receipt["fingerprint"])
            self.assertEqual(fresh.receipt(rid)["status"], "committed")
            self.assertEqual(operator.receipt(rid), fresh.receipt(rid))
            self.assertEqual(mcp.post('/v1/enrollment/preview', json={'request_id': rid}).status_code, 404)
            self.assertTrue(fresh.receipt(rid)["current_active"])
            revoke = admin.post("/v1/enrollment/revoke-preview", json={"binding_id": receipt["binding_id"]})
            self.assertEqual(revoke.status_code, 200)
            rp = revoke.json()
            revoke_id = rp["operation"]["request_id"]
            self.assertEqual(rp["operation"]["expected_version"], 1)
            self.assertFalse(call("jack_list_missions").get("isError", False))
            sig = base64.b64encode(self.admin.sign(base64.b64decode(rp["signature_message"]))).decode()
            done = admin.post("/v1/enrollment/approve", json={"request_id": revoke_id, "signature": sig})
            self.assertEqual(done.status_code, 200, done.text)
            self.assertEqual(done.json()["version"], 2)
            self.assertTrue(call("jack_list_missions").get("isError"))
            self.assertFalse(fresh.receipt(rid)["current_active"])
            self.assertTrue(call("jack_request_enrollment").get("isError"))
            self.assertEqual(self.count("owner_binding_admin_receipts"), 2)

    def test_expired_proposal_discards_proof_without_grant(self):
        broker = EnrollmentBroker(self.settings, self.verifier, self.admin.public_key())
        request = broker.request(self.credential)
        rid = request["request_id"]
        with patch("ops_agent.owner_enrollment_broker.time.time", return_value=request["expires"]):
            broker.discard_expired()
            self.assertEqual(len(broker.pending), 0)
            with self.assertRaisesRegex(CoreRejected, "enrollment_request_absent_or_expired"):
                broker.preview(rid)
        self.assertEqual(self.count("owner_adapter_bindings"), 0)
        self.assertEqual(broker.receipt(rid)["status"], "no_committed_receipt")

    def test_private_socket_isolated_and_no_overwrite(self):
        directory = self.path.parent / "private"
        directory.mkdir(mode=0o700)
        path = directory / "admin.sock"
        with private_socket(path) as sock:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertTrue(stat.S_ISSOCK(path.stat().st_mode))
            self.assertEqual(sock.getsockname(), str(path))
            with transport(path):
                pass
            with self.assertRaises(OSError):
                with private_socket(path):
                    pass
        self.assertFalse(path.exists())
        path.write_text("existing fixture")
        with self.assertRaises(OSError):
            with private_socket(path):
                pass
        self.assertEqual(path.read_text(), "existing fixture")
        directory.chmod(0o755)
        with self.assertRaises(ValueError):
            with private_socket(directory / "second.sock"):
                pass

    def test_schema_preflight_no_new_db_or_trust_from_writable_path(self):
        absent = self.path.parent / "absent.sqlite"
        import sqlite3
        with self.assertRaises(sqlite3.OperationalError):
            prepare_schema(absent)
        self.assertFalse(absent.exists())
        public_key = self.path.parent / "fixture-public.pem"
        public_key.write_bytes(self.admin.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        with self.assertRaises(ValueError):
            load_admin_public_key(public_key)


    def test_real_dual_listener_isolation(self):
        broker = EnrollmentBroker(self.settings, self.verifier, self.admin.public_key())
        directory = self.path.parent / "runtime"
        directory.mkdir(mode=0o700)
        path = directory / "admin.sock"
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = reserve.getsockname()[1]
        public = build_app(self.settings, self.verifier.config, loopback_port=port,
                           enrollment_broker=broker)
        private = build_admin_app(broker)

        async def run(sock):
            task = asyncio.create_task(serve_pair(public, private, broker, port, sock))
            try:
                async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                             trust_env=False, timeout=1.0) as tcp:
                    async with httpx.AsyncClient(base_url="http://localhost",
                                                 transport=httpx.AsyncHTTPTransport(uds=str(path)),
                                                 trust_env=False, timeout=1.0) as uds:
                        for _ in range(100):
                            if task.done():
                                await task
                            try:
                                a = await tcp.post("/v1/enrollment/preview", json={"request_id":"x"})
                                b = await uds.post("/v1/enrollment/preview", json={"request_id":"x"})
                                break
                            except (httpx.ConnectError, httpx.ReadError):
                                await asyncio.sleep(.05)
                        else:
                            self.fail("both isolated listeners did not become ready")
                        self.assertEqual(a.status_code, 404)
                        self.assertEqual(b.status_code, 409)
                        self.assertEqual((await uds.post("/mcp", json={})).status_code, 404)
                        response = await tcp.post("/mcp", headers={
                            "Authorization": "Bearer " + self.credential,
                            "Accept": "application/json, text/event-stream",
                            "MCP-Protocol-Version": "2025-11-25",
                        }, json={"jsonrpc":"2.0","id":1,"method":"tools/call",
                                 "params":{"name":"jack_request_enrollment","arguments":{}}})
                        self.assertEqual(response.status_code, 200)
                        result = response.json()["result"]
                        self.assertFalse(result.get("isError", False))
                        self.assertIn("awaiting_independent_approval", json.dumps(result))
                        self.assertEqual(self.count("owner_adapter_bindings"), 0)
            finally:
                task.cancel()
                try:
                    await asyncio.wait_for(task, timeout=12)
                except asyncio.CancelledError:
                    pass

        with private_socket(path) as sock:
            asyncio.run(run(sock))
        self.assertFalse(path.exists())
