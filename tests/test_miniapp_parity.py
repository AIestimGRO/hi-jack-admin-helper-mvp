import hashlib
import hmac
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
from app import miniapp_link as link, miniapp_native_identity as ident
from app.miniapp_bridge import build_bridge
from app.miniapp_native_vault import run, Query as Vault
from app.services.member_accounts import session_token_hash

INSTANCE="synthetic-source-v1"
SECRET="l"*40
NATIVE="n"*40


class ExistingWallet(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,{
            "HJC_MINIAPP_LINK_ENABLED":"true","HJC_MINIAPP_LINK_TOKEN":SECRET,
            "HJC_MINIAPP_BRIDGE_ENABLED":"true","HJC_MINIAPP_BRIDGE_TOKEN":"r"*40,
            "HJC_MINIAPP_BRIDGE_INSTANCE":INSTANCE,"HJC_MINIAPP_BRIDGE_HOSTS":"testserver",
            "HJC_MINIAPP_LINK_MEMBER_ORIGIN":"https://testserver",
            "HJC_MINIAPP_NATIVE_ENABLED":"true","HJC_MINIAPP_NATIVE_TOKEN":NATIVE,
            "HJC_MINIAPP_NATIVE_VAULT_ENABLED":"true","HJC_MINIAPP_PHONE_PROOF_ENABLED":"true"}))
        self.path=Path(self.enterContext(tempfile.TemporaryDirectory()))/"demo.sqlite"
        self.settings=SimpleNamespace(member_portal_enabled=True,secure_cookie=True,secret_key="demo",db_path=self.path)
        self.db=sqlite3.connect(self.path)
        self.db.row_factory=sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript("""
          CREATE TABLE clients(id INTEGER,telegram_user_id TEXT,telegram_id TEXT,app_user_id INTEGER,
              first_name TEXT,nickname TEXT,username TEXT,phone_raw TEXT,phone_full TEXT,phone_local TEXT);
          CREATE TABLE member_accounts(id INTEGER,client_id INTEGER,is_active INTEGER,email_verified_at TEXT,session_version INTEGER);
          CREATE TABLE member_sessions(id INTEGER,account_id INTEGER,token_hash TEXT,session_version INTEGER,
              expires_at TEXT,last_used_at TEXT,revoked_at TEXT,created_at TEXT);
          CREATE TABLE jackcoin_ledger(id INTEGER,client_id INTEGER,amount INTEGER,operation_type TEXT,source_type TEXT,source_id INTEGER,created_at TEXT);
          CREATE TABLE vault_member_rewards(id INTEGER,client_id INTEGER,catalog_reward_id INTEGER);
          CREATE TABLE vault_catalog_rewards(id INTEGER,title TEXT);
          CREATE TABLE quiz_submissions(id INTEGER,client_id INTEGER,campaign_code TEXT);
          CREATE TABLE quiz_campaigns(code TEXT,title TEXT);
          INSERT INTO clients(id,nickname,phone_raw,phone_full,phone_local) VALUES(25,'River','8 (999) 000-11-22','+79990001122','9990001122');
          INSERT INTO member_accounts VALUES(11,25,1,'verified',1);
          INSERT INTO jackcoin_ledger VALUES(1,25,1382,'income','quiz',1,CURRENT_TIMESTAMP),
               (2,25,-10,'vault_purchase','vault_reward',88,CURRENT_TIMESTAMP),
               (3,26,10000,'income','quiz',1,CURRENT_TIMESTAMP);
        """)
        self.db.execute("INSERT INTO member_sessions VALUES(21,11,?,1,datetime('now','+1 day'),CURRENT_TIMESTAMP,NULL,CURRENT_TIMESTAMP)",
                        (session_token_hash('demo','session'),))
        self.db.commit()
        self.auth={"Authorization":"Bearer "+SECRET}
        self.client=self.enterContext(TestClient(build_bridge(self.path)))
        self.tag=hmac.new(SECRET.encode(),b"jackside-phone-v1|synthetic-source-v1|10101|79990001122",hashlib.sha256).hexdigest()
        self.payload=dict(telegram_id="10101",source_instance=INSTANCE,phone_tag=self.tag)
        self.base="/api/miniapp-bridge/v1/link-"

    def issue(self):
        return link.issue(self.path,self.settings,"session")

    def redeem(self):
        data=dict(self.payload,code=self.issue())
        self.assertEqual(self.client.post(self.base+"redeem",json=dict(data,phone_tag="a"*64),headers=self.auth).status_code,404)
        res=self.client.post(self.base+"redeem",json=data,headers=self.auth)
        self.assertEqual(res.status_code,200,res.text)
        self.assertEqual(self.client.post(self.base+"redeem",json=data,headers=self.auth).status_code,404)
        self.assertEqual(res.json()["method"],"phone")
        self.assertNotIn("phone_tag",res.text)
        return dict(self.payload,proof_id=res.json()["proof_id"],client_id=25)

    def test_existing_jc_never_moves_and_other_balance_stays_private(self):
        before=list(self.db.execute("SELECT * FROM jackcoin_ledger"))
        req=self.redeem()
        self.assertEqual(self.client.post(self.base+"check",json=req,headers=self.auth).status_code,200)
        req["phone_proof_id"]=req.pop("proof_id")
        p=ident.Principal(**req,identity_id=uuid.uuid4())
        for view,amount in (("income",1382),("spent",-10)):
            data=run(self.settings,Vault(principal=p,action=view,offset=0))
            self.assertEqual((data['balance'],data['income'],data['spent']),(1372,1382,10))
            self.assertEqual([r["amount"] for r in data["items"]],[amount])
        self.assertEqual(list(self.db.execute("SELECT * FROM jackcoin_ledger")),before)
        self.assertIsNone(self.db.execute("SELECT telegram_user_id FROM clients").fetchone()[0])
        for bad in [dict(phone_tag="0"*64),dict(phone_proof_id=uuid.uuid4()),dict(telegram_id="88888"),dict(client_id=26)]:
            with self.assertRaises(HTTPException):
                ident.member(self.db,p.model_copy(update=bad))
        self.db.execute("UPDATE clients SET phone_full='+79990003344'")
        with self.assertRaises(HTTPException):
            ident.member(self.db,p)

    def test_ambiguous_source_blocks_link_even_after_redeem(self):
        req=self.redeem()
        self.db.execute("INSERT INTO clients(id,phone_raw) VALUES(26,'+7 999 000 11 22')")
        self.db.commit()
        self.assertEqual(self.client.post(self.base+"check",json=req,headers=self.auth).status_code,404)

    def test_source_session_and_existing_telegram_protected(self):
        req=self.redeem()
        self.db.execute("UPDATE member_sessions SET revoked_at=CURRENT_TIMESTAMP")
        self.db.commit()
        self.assertEqual(self.client.post(self.base+"check",json=req,headers=self.auth).status_code,404)

    def test_conflicting_account_or_missing_flag_cannot_issue(self):
        for sql in ("UPDATE clients SET telegram_id='999'","UPDATE clients SET telegram_id=NULL,app_user_id=42"):
            self.db.execute(sql)
            self.db.commit()
            with self.assertRaises(HTTPException):
                self.issue()
        self.db.execute("UPDATE clients SET app_user_id=NULL")
        self.db.commit()
        with patch.dict(os.environ,{"HJC_MINIAPP_PHONE_PROOF_ENABLED":"false"}):
            with self.assertRaises(HTTPException):
                self.issue()

    def test_loyalty_only_counts_unique_finished_issues(self):
        from app.miniapp_native_summary import loyalty
        self.db.executescript("""
            ALTER TABLE quiz_submissions ADD COLUMN main_round_completed INTEGER DEFAULT 1;
            ALTER TABLE quiz_submissions ADD COLUMN timed_out INTEGER DEFAULT 0;
            ALTER TABLE quiz_submissions ADD COLUMN max_correct_count INTEGER DEFAULT 4;
            ALTER TABLE quiz_submissions ADD COLUMN is_duplicate INTEGER DEFAULT 0;
            INSERT INTO quiz_submissions VALUES
             (101,25,'first',1,0,4,0),(102,25,'first',1,0,4,0),(103,25,'late',1,1,4,0),
             (104,25,'invalid',0,0,4,0),(105,26,'other',1,0,4,0),(106,25,'dupe',1,0,4,1);
        """)
        values=loyalty(self.db,25)["completed"]
        self.assertEqual(len(values),1)
        self.assertRegex(values[0],r"^[a-f0-9]{64}$")
        self.assertNotEqual(values,loyalty(self.db,26)["completed"])

    def test_board_consent_is_mandatory(self):
        from app import miniapp_league as league
        row=dict(client_id=25,completed_count=4,correct_total=39,rating_score=81.6,place=1,points=120)
        self.db.executescript("""
          CREATE TABLE member_public_rating_consent_state(account_id INTEGER,granted INTEGER,document_version TEXT,categories_json TEXT);
          CREATE TABLE legal_reference_documents(code TEXT,is_active INTEGER,version TEXT);
          CREATE TABLE member_profile_visibility(account_id INTEGER,category TEXT,is_visible INTEGER);
          INSERT INTO legal_reference_documents VALUES('public-rating-consent',1,'v1');
        """)
        def board():
            return league.project(self.db,{"month":[row],"all_time":[row]})
        self.assertFalse(board()["month"])
        self.db.execute("""INSERT INTO member_public_rating_consent_state VALUES(11,1,'v1','{"nickname":true,"place":true,"result":true,"participation_stats":true}')""")
        self.assertEqual(board()["month"],[dict(nickname="River",games=4,correct=39,score=81.6,place=1)])
        self.assertEqual(board()["all_time"][0]["score"],120)
        self.db.execute("INSERT INTO member_profile_visibility VALUES(11,'result',0)")
        self.assertFalse(board()["month"])
        self.db.execute("DELETE FROM member_profile_visibility")
        self.db.execute("UPDATE member_public_rating_consent_state SET categories_json=replace(categories_json,'true','false')")
        self.assertFalse(board()["month"])
        self.db.execute("UPDATE member_public_rating_consent_state SET categories_json=replace(categories_json,'false','true')")
        self.db.execute("UPDATE legal_reference_documents SET version='v2'")
        self.assertFalse(board()["all_time"])

    def test_real_schema_machine_only_league_and_quiz_receipts(self):
        from app.main import create_app
        from app.config import Settings
        from app.db import transaction
        settings=Settings(db_path=self.path.with_name("native.sqlite"),secure_cookie=True,
            admin_pin="2468",member_portal_enabled=True,timezone_name="Europe/Moscow",
            secret_key="this-is-only-a-test-isolated-native-app-key")
        self.enterContext(patch.dict(os.environ,{"HJC_MINIAPP_NATIVE_SUMMARY_ENABLED":"true"}))
        app=create_app(settings)
        client=TestClient(app,base_url="https://testserver")
        self.addCleanup(client.close)
        with transaction(settings.db_path) as db:
            cid=db.execute("INSERT INTO clients(first_name,telegram_user_id,source) VALUES('Demo','54231','test')").lastrowid
            db.execute("""INSERT INTO member_accounts(client_id,email,email_normalized,password_hash,email_verified_at)
                VALUES(?,'fixture@example.invalid','fixture@example.invalid','test-hash',CURRENT_TIMESTAMP)""",(cid,))
        base="/api/miniapp-bridge/v3/"
        auth={"Authorization":"Bearer "+NATIVE}
        user=dict(identity_id=str(uuid.uuid4()),source_instance=INSTANCE,client_id=cid,telegram_id="54231")
        for path,body in (("leaderboard",{"source_instance":INSTANCE}),("loyalty",{"principal":user})):
            self.assertNotEqual(client.post(base+path,json=body).status_code,200)
            result=client.post(base+path,json=body,headers=auth)
            self.assertEqual(result.status_code,200,result.text)
            self.assertNotIn("fixture@",result.text)
            if path=="leaderboard":
                self.assertEqual(result.json()["month"],[])
                self.assertEqual(result.json()["all_time"],[])
            else:
                self.assertEqual(result.json()["completed"],[])
                self.assertNotEqual(client.post(base+path,json={"principal":dict(user,client_id=cid+1)},headers=auth).status_code,200)
