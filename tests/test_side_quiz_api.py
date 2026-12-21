"""Only disposable SQLite and ASGI clients; no external connections or notifications."""
import copy
import os
import secrets
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import transaction
from app.main import create_app

ROOT = "/api/integrations/v1/quiz/"


def sample():
    target = (datetime.now(timezone(timedelta(hours=3))) + timedelta(days=2)).replace(
        hour=19, minute=0, second=0, microsecond=0,
    )
    def item(n):
        return {"text": f"Закрытая проверка. Вопрос {n}?", "correct": n % 4,
                "options": [f"Ответ {n}.{i}" for i in range(4)]}
    return {"title": "Синтетический выпуск", "starts_at": target.isoformat(),
            "main": [item(n) for n in range(4)], "final": item(4)}


class PublisherHTTP(unittest.TestCase):
    def setUp(self):
        self.payload = sample()
        key = secrets.token_hex(32)
        self.auth = {"Authorization": "Bearer " + key}
        self.enterContext(patch.dict(os.environ, {
            "HJC_OPS_API_ENABLED": "true", "HJC_OPS_API_TOKEN": "r"*48,
            "HJC_OPS_API_HOSTS": "testserver", "HJC_OPS_API_SCOPES": "quiz.publish,vault.cards.read",
            "HJC_QUIZ_API_TOKEN": key, "HJC_QUIZ_API_HOST": "testserver",
            "HJC_QUIZ_API_ENABLED": "true", "HJC_QUIZ_PUBLISH_ENABLED": "true",
            "HJC_MINIAPP_BRIDGE_ENABLED": "true", "HJC_MINIAPP_NATIVE_ENABLED": "true",
            "HJC_MINIAPP_BRIDGE_TOKEN": "b"*42, "HJC_MINIAPP_NATIVE_TOKEN": "n"*42,
            "HJC_MINIAPP_BRIDGE_INSTANCE": "synthetic-source-v1", "HJC_MINIAPP_BRIDGE_HOSTS": "testserver",
        }))
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = tmp / "quiz.sqlite"
        app = create_app(Settings(
            db_path=self.db, secret_key=secrets.token_hex(32), admin_pin="2468",
            timezone_name="Europe/Moscow", secure_cookie=True, member_portal_enabled=True,
            telegram_notifications_enabled=False,
        ))
        self.client = TestClient(app, base_url="https://testserver")
        self.addCleanup(self.client.close)
        with transaction(self.db) as c:
            admin = c.execute("""INSERT INTO admins(username,display_name,pin_hash,role)
                VALUES('local-owner','Local Owner','no-login','master_admin')""").lastrowid
            self.admin = admin
            os.environ["HJC_QUIZ_API_ADMIN_ID"] = str(admin)
            cid = c.execute("""INSERT INTO clients(first_name,source,telegram_user_id)
                VALUES('Test','test','99170002')""").lastrowid
            c.execute("""INSERT INTO member_accounts(client_id,email,email_normalized,password_hash,email_verified_at)
                VALUES(?,'local@example.invalid','local@example.invalid','no-login',CURRENT_TIMESTAMP)""",(cid,))
            self.principal = {"client_id": cid, "identity_id": str(uuid.uuid4()),
                              "telegram_id": "99170002", "source_instance": "synthetic-source-v1"}
            self.before = c.execute("SELECT COUNT(*) FROM jackside_issues").fetchone()[0]

    def count(self):
        with transaction(self.db) as c:
            return c.execute("SELECT COUNT(*) FROM jackside_issues").fetchone()[0] - self.before

    def request(self, name, **extra):
        return self.client.post(ROOT+name, json={"payload": self.payload, **extra}, headers=self.auth)

    def test_isolated_credentials_and_gates(self):
        with patch.dict(os.environ, HJC_QUIZ_API_ENABLED="false"):
            self.assertEqual(self.request("preview").status_code, 404)
        for headers in ({}, {"Authorization":"Bearer "+"r"*48}, {"Authorization":"Bearer "+"n"*42}):
            self.assertEqual(self.client.post(ROOT+"preview", headers=headers, json={}).status_code, 401)
        self.assertEqual(self.client.post("https://other.invalid"+ROOT+"preview", headers=self.auth, json={}).status_code, 404)
        self.assertEqual(self.client.post("http://testserver"+ROOT+"preview", headers=self.auth, json={}).status_code, 404)
        with patch.dict(os.environ,HJC_QUIZ_API_TOKEN="r"*48):
            self.assertEqual(self.request("preview").status_code, 404)
        with patch.dict(os.environ,HJC_QUIZ_PUBLISH_ENABLED="false"):
            self.assertEqual(self.request("publish",approval="a"*64).status_code,403)
        self.assertEqual(self.count(),0)

    def test_body_and_identity(self):
        self.assertEqual(self.request("preview",admin_id=self.admin).status_code,422)
        self.assertEqual(self.request("publish").status_code,422)
        big = self.client.post(ROOT+"preview", content=b" "*70000,
            headers={**self.auth,"Content-Type":"application/json"})
        self.assertEqual(big.status_code,413)
        self.assertEqual(self.request("preview", now="2027-01-01").status_code,422)
        self.assertEqual(self.count(),0)

    def test_inactive_or_restricted_actor(self):
        with transaction(self.db) as c:
            c.execute("INSERT INTO admin_access_profiles(admin_id,access_role) VALUES(?,'bartender')",(self.admin,))
        self.assertEqual(self.request("preview").status_code,403)
        with transaction(self.db) as c:
            c.execute("DELETE FROM admin_access_profiles WHERE admin_id=?",(self.admin,))
            c.execute("UPDATE admins SET is_active=0 WHERE id=?",(self.admin,))
        self.assertEqual(self.request("preview").status_code,403)
        self.assertEqual(self.count(),0)

    def test_exact_approval_and_database_readback(self):
        original = copy.deepcopy(self.payload)
        preview = self.request("preview")
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(preview.headers["cache-control"],"no-store")
        self.assertEqual(preview.json()["payload"],original)
        approval = preview.json()["sha256"]
        self.assertRegex(approval,r"^[0-9a-f]{64}$")
        self.assertEqual(self.count(),0)
        self.payload["final"]["text"] = "Изменённый финал?"
        self.assertEqual(self.request("publish",approval=approval).status_code,409)
        self.assertEqual(self.count(),0)
        self.payload = original
        first = self.request("publish",approval=approval)
        self.assertEqual(first.status_code,200,first.text)
        receipt = first.json()
        self.assertTrue(receipt["created"])
        self.assertEqual(receipt["sha256"],approval)
        self.assertEqual(receipt["status"],"scheduled")
        self.assertEqual(receipt["starts_at"],original["starts_at"])
        again = self.request("publish",approval=approval)
        self.assertEqual(again.json(),dict(receipt,created=False))
        self.assertEqual(self.count(),1)
        verify = self.request("verify",approval=approval)
        self.assertEqual(verify.status_code,200)
        self.assertEqual(verify.json(),dict(receipt,created=False))
        self.assertEqual(self.count(),1)
        with transaction(self.db) as c:
            counts=dict(c.execute("SELECT game_round,COUNT(*) FROM quiz_questions WHERE campaign_code=? GROUP BY game_round",
                                  (receipt["campaign"],)).fetchall())
        self.assertEqual(counts,{"main":4,"final":1})


    def test_existing_ops_and_quiz_keys_do_not_overlap(self):
        no_auth=self.client.get("/api/integrations/v1/health")
        self.assertEqual(no_auth.status_code,401)
        self.assertEqual(self.client.get("/api/integrations/v1/health",headers=self.auth).status_code,401)
        caps=self.client.get("/api/integrations/v1/capabilities",headers={"Authorization":"Bearer "+"r"*48})
        self.assertEqual(caps.status_code,200)
        self.assertFalse(caps.json()["quiz_write_enabled"])
        self.assertEqual(caps.json()["scopes"],["vault.cards.read"])
        self.assertEqual(self.count(),0)
        self.assertEqual(self.client.get("/health/ready").status_code,200)
