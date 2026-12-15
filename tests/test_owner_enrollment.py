"""Real OwnerCore schema and real signed test credentials; no network or production."""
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
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

from ops_agent.core import Settings, Store
from ops_agent.owner_core import CoreRejected, OwnerCore, identity_hash
from ops_agent.owner_mcp import CONNECT, OAuthConfig, JWTVerifier, build_app
from starlette.testclient import TestClient
from ops_agent.owner_enrollment import BindingAdministration, BindingOperation, install_audit_schema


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
