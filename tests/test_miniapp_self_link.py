"""Isolated v3 self-service tests. No real accounts, OAuth or outbound mail."""
import os
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import miniapp_native_identity as ident
from app.miniapp_bridge import build_bridge


NATIVE = "native-test-" + "x" * 36
INSTANCE = "synthetic-source-test"
AUTH = {"Authorization": "Bearer " + NATIVE}
URL = "/api/miniapp-bridge/v3/self-link"
ADDRESS = "player@example.invalid"


class SelfLink(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "HJC_MINIAPP_BRIDGE_ENABLED": "true", "HJC_MINIAPP_BRIDGE_TOKEN": "r"*40,
            "HJC_MINIAPP_BRIDGE_INSTANCE": INSTANCE, "HJC_MINIAPP_BRIDGE_HOSTS": "testserver",
            "HJC_MINIAPP_NATIVE_ENABLED": "true", "HJC_MINIAPP_NATIVE_TOKEN": NATIVE,
            "HJC_MINIAPP_NATIVE_VAULT_ENABLED": "true", "HJC_MINIAPP_SELF_LINK_ENABLED": "true",
        }))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "synthetic.sqlite"
        self.cfg = SimpleNamespace(
            db_path=self.path, secret_key="unit-test-"+"k"*32, member_portal_enabled=True,
            smtp_host="invalid", smtp_port=587, smtp_starttls=True, smtp_username="",
            smtp_password="", smtp_from="no-reply@example.invalid")
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE clients(id INTEGER PRIMARY KEY,telegram_user_id TEXT,telegram_id TEXT,
                app_user_id TEXT,first_name TEXT,nickname TEXT,username TEXT,phone_raw TEXT,
                phone_full TEXT,phone_local TEXT);
            CREATE TABLE member_accounts(id INTEGER PRIMARY KEY,client_id INTEGER UNIQUE,
                email TEXT, email_normalized TEXT UNIQUE,is_active INTEGER,email_verified_at TEXT,session_version INTEGER);
            INSERT INTO clients(id,nickname) VALUES(5,'test'),(6,'other');
            INSERT INTO member_accounts VALUES(1,5,'player@example.invalid','player@example.invalid',1,'verified',1),
                (2,6,'other@example.invalid','other@example.invalid',1,'verified',1);
            CREATE TABLE jackcoin_ledger(id INTEGER,client_id INTEGER,amount INTEGER,
                operation_type TEXT,source_type TEXT,source_id INTEGER,created_at TEXT);
            CREATE TABLE vault_member_rewards(id INTEGER,client_id INTEGER,catalog_reward_id INTEGER);
            CREATE TABLE vault_catalog_rewards(id INTEGER,title TEXT);
            CREATE TABLE quiz_submissions(id INTEGER,client_id INTEGER,campaign_code TEXT);
            CREATE TABLE quiz_campaigns(code TEXT,title TEXT);
            INSERT INTO jackcoin_ledger VALUES(1,5,531,'income','quiz',1,CURRENT_TIMESTAMP),
                (2,5,-12,'vault_purchase','vault_reward',88,CURRENT_TIMESTAMP),
                (3,6,99999,'income','quiz',1,CURRENT_TIMESTAMP);
        """)
        app = SimpleNamespace(state=SimpleNamespace(settings=self.cfg))
        self.client = self.enterContext(TestClient(build_bridge(self.path, app)))
        self.mail = self.enterContext(patch("app.services.quiz_mail.send_member_email_code"))
        self.clock = self.enterContext(patch("app.miniapp_self_link._now", return_value=20000))
        self.target = dict(identity_id=str(uuid.uuid4()), source_instance=INSTANCE, telegram_id="123456")

    def post(self, action, **data):
        return self.client.post(URL, json={**self.target, "action":action, **data}, headers=AUTH)

    def send(self, **data):
        r = self.post("send", **{"email":ADDRESS.upper(), **data})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(set(r.json()), {"schema_version","status","challenge_id"})
        self.assertEqual(r.json()["status"], "code_sent")
        self.assertEqual(str(uuid.UUID(r.json()["challenge_id"])), r.json()["challenge_id"])
        return r.json()["challenge_id"]

    def challenge(self):
        ident_ = self.send()
        self.mail.assert_called_once()
        mail = self.mail.call_args.kwargs
        self.assertEqual(mail["recipient"], ADDRESS)
        self.assertEqual(mail["purpose"], "miniapp_link")
        self.assertRegex(mail["code"], "^[0-9]{6}$")
        return {"challenge_id":ident_, "code":mail["code"]}

    def bind(self, receipt, method="email"):
        self.assertEqual(receipt, {**self.target, "schema_version":3, "status":"linked",
            "client_id":5, "source_account_id":1, "proof_id":receipt["proof_id"], "method":method})
        user = dict(self.target, client_id=5, source_account_id=1, self_proof_id=receipt["proof_id"])
        with self.assertRaises(HTTPException):
            ident.member(self.db, ident.Principal(**user))
        self.assertNotEqual(self.post("confirm",proof_id=receipt["proof_id"],identity_id=str(uuid.uuid4())).status_code,200)
        for _ in range(2):
            self.assertEqual(self.post("confirm",proof_id=receipt["proof_id"]).json(), receipt)
        self.assertEqual(self.post("auto").json(),receipt)
        with self.assertRaises(HTTPException):
            ident.member(self.db, ident.Principal(**self.target,client_id=5))
        return user

    def mutate(self, statement):
        self.db.execute(statement)
        self.db.commit()

    def test_machine_auth_and_no_echo(self):
        self.assertEqual(self.client.post(URL,json={}).status_code,401)
        self.assertEqual(self.client.post(URL,json={},headers=AUTH).status_code,422)
        response = self.post("auto", email=ADDRESS, code="654321")
        self.assertNotIn(ADDRESS,response.text)
        self.assertNotIn("654321",response.text)
        self.assertNotEqual(response.status_code,200)
        self.assertNotEqual(self.post("auto",source_instance="synthetic-wrong-source").status_code,200)
        self.assertNotEqual(self.post("auto",telegram_id="9007199254740992").status_code,200)
        os.environ["HJC_MINIAPP_SELF_LINK_ENABLED"] = "false"
        self.assertEqual(self.post("auto").status_code,404)
        self.mail.assert_not_called()

    def test_email_preserves_existing_account_and_real_wallet(self):
        before = [list(self.db.execute("SELECT * FROM "+name)) for name in ("clients","member_accounts","jackcoin_ledger")]
        self.assertEqual(self.post("auto").json(),{"schema_version":3,"status":"email_required"})
        params = self.challenge()
        response = self.post("verify",**params)
        self.assertEqual(response.status_code,200,response.text)
        self.assertNotEqual(self.post("verify",**params).status_code,200)
        principal = self.bind(response.json())
        result = self.client.post("/api/miniapp-bridge/v3/vault",json={
            "principal":principal, "action":"income","offset":0},headers=AUTH)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()["balance"],519)
        self.assertNotIn(ADDRESS,result.text)
        self.assertEqual(before,[list(self.db.execute("SELECT * FROM "+name)) for name in ("clients","member_accounts","jackcoin_ledger")])
        for bad in ({"telegram_id":None},{"identity_id":str(uuid.uuid4())},{"client_id":6},
                    {"source_account_id":2},{"binding_id":str(uuid.uuid4())},{"phone_tag":"e"*64}):
            with self.assertRaises(HTTPException):
                ident.member(self.db,ident.Principal(**{**principal,**bad}))
        self.mutate("UPDATE member_accounts SET session_version=2 WHERE id=1")
        with self.assertRaises(HTTPException):
            ident.member(self.db,ident.Principal(**principal))

    def test_browser_target_separate(self):
        self.target["telegram_id"] = None
        params = self.challenge()
        self.assertNotEqual(self.post("verify",**params,telegram_id="123456").status_code,200)
        receipt = self.post("verify",**params).json()
        principal = ident.Principal(**self.bind(receipt))
        self.assertEqual(ident.member(self.db,principal)["client_id"],5)
        self.mutate("UPDATE clients SET telegram_user_id='654321' WHERE id=5")
        with self.assertRaises(HTTPException):
            ident.member(self.db,principal)

    def test_attempt_budget_persisted_on_rollback_and_not_available_to_other_target(self):
        params = self.challenge()
        self.assertEqual(self.post("verify",**params,identity_id=str(uuid.uuid4())).status_code,404)
        bad = dict(params,code=f"{(int(params['code'])+1)%1000000:06d}")
        for _ in range(5):
            self.assertEqual(self.post("verify",**bad).status_code,404)
        self.assertEqual(self.post("verify",**params).status_code,404)
        self.assertEqual(self.post("auto").json()["status"],"email_required")

    def test_otp_expired_and_resend_rate_limited(self):
        params = self.challenge()
        self.send()
        self.mail.assert_called_once()
        self.clock.return_value += 301
        self.assertEqual(self.post("verify",**params).status_code,404)
        self.send()
        self.assertEqual(self.mail.call_count,2)

    def test_retry_after_lost_verify_response_and_temporary_reservation(self):
        receipt = self.post("verify",**self.challenge()).json()
        self.assertEqual(self.post("auto").json(), receipt)
        self.assertNotEqual(self.post("auto",identity_id=str(uuid.uuid4())).json().get("status"),"linked")
        self.clock.return_value += 601
        self.assertEqual(self.post("confirm",proof_id=receipt["proof_id"]).status_code,404)
        self.assertEqual(self.post("auto").json()["status"],"email_required")
        self.mail.reset_mock()
        self.target["identity_id"] = str(uuid.uuid4())
        self.target["telegram_id"] = "789012"
        self.bind(self.post("verify",**self.challenge()).json())

    def test_no_proof_for_mismatched_address_or_source_change(self):
        self.send(email="unknown@example.invalid")
        self.mail.assert_not_called()
        self.clock.return_value += 61
        params = self.challenge()
        self.mutate("UPDATE member_accounts SET email_verified_at='later' WHERE id=1")
        self.assertEqual(self.post("verify",**params).status_code,404)

    def test_invalid_or_busy_mappings_indistinguishable(self):
        for statement in (
            "UPDATE clients SET telegram_user_id='999999' WHERE id=5",
            "UPDATE clients SET telegram_user_id=NULL, telegram_id='999999' WHERE id=5",
            "UPDATE clients SET telegram_id=NULL, app_user_id='991' WHERE id=5",
            "UPDATE clients SET app_user_id=NULL, telegram_user_id='123456' WHERE id=6",
            "UPDATE member_accounts SET is_active=0 WHERE id=1",
        ):
            self.mutate(statement)
            self.clock.return_value += 3700
            self.send()
            self.assertNotEqual(self.post("auto").json().get("status"),"linked")
        self.mail.assert_not_called()

    def test_raw_telegram_id_requires_email(self):
        self.mutate("UPDATE clients SET telegram_user_id='123456' WHERE id=5")
        self.assertEqual(self.post("auto").json()["status"],"email_required")
        self.bind(self.post("verify",**self.challenge()).json())

    def test_telegram_provenance_no_old_member_login(self):
        from app.miniapp_self_link import record_oidc
        self.mutate("UPDATE clients SET telegram_user_id='123456' WHERE id=5")
        record_oidc(self.db,1,5,"123456")
        self.db.commit()
        receipt = self.post("auto").json()
        principal = ident.Principal(**self.bind(receipt,"telegram"))
        self.assertEqual(ident.member(self.db,principal)["client_id"],5)
        self.mail.assert_not_called()
        self.mutate("UPDATE clients SET telegram_user_id=NULL WHERE id=5")
        self.mutate("UPDATE clients SET telegram_user_id='123456' WHERE id=5")
        with self.assertRaises(HTTPException):
            ident.member(self.db,principal)
        self.assertNotEqual(self.post("auto").json().get("status"),"linked")

    def test_no_competing_receipts(self):
        self.bind(self.post("verify",**self.challenge()).json())
        self.clock.return_value += 3700
        self.target.update(identity_id=str(uuid.uuid4()), telegram_id="787878")
        self.send()
        self.mail.assert_called_once()
        self.assertNotEqual(self.post("auto").json().get("status"),"linked")

    def test_existing_browser_binding_excluded(self):
        ident._schema(self.db)
        self.mutate("""INSERT INTO miniapp_native_bindings VALUES('binding','id','proof','target','instance',5,1,1,'verified',0,NULL)""")
        self.send()
        self.mail.assert_not_called()

    def test_pending_expiration_and_conflict_before_confirm(self):
        receipt = self.post("verify",**self.challenge()).json()
        self.mutate("UPDATE clients SET app_user_id='other' WHERE id=5")
        self.assertNotEqual(self.post("confirm",proof_id=receipt["proof_id"]).status_code,200)

    def test_delivery_failure_invalidates_pending_code(self):
        self.mail.side_effect = RuntimeError("transport unavailable")
        self.send()
        self.mail.assert_called_once()
        params = {"challenge_id":self.db.execute("SELECT id FROM miniapp_self_challenges LIMIT 1").fetchone()[0],
                  "code":self.mail.call_args.kwargs["code"]}
        self.assertEqual(self.post("verify",**params).status_code,404)
