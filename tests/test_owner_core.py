"""Synthetic adapter-service tests: real shared SQLite/MissionDesk; no network."""
from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import json
from ops_agent.core import Settings, Store
from ops_agent.owner_core import OwnerCore, CoreRejected, VerifiedIdentity, identity_hash, SCOPES
from ops_agent import agent_runtime as runtime

class OwnerCoreTests(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack()
        self.addCleanup(self.stack.close)
        directory=self.stack.enter_context(tempfile.TemporaryDirectory())
        self.store=Store(Path(directory)/"ops.sqlite")
        self.addCleanup(self.store.conn.close)
        self.settings=Settings(1,frozenset({-1}),ai_enabled=True,sending_enabled=True)
        self.identities={"fixture-a":VerifiedIdentity("synthetic-issuer","a","chatgpt"),
                         "fixture-b":VerifiedIdentity("synthetic-issuer","b","telegram"),
                         "fixture-staff":VerifiedIdentity("synthetic-issuer","staff","telegram")}
        self.core=OwnerCore(self.settings,self.store,self.identities.get)
        self.db=self.store.conn
        for token in ("fixture-a","fixture-b"):
            ident=self.identities[token]
            self.db.execute("INSERT INTO owner_adapter_bindings(identity_hash,channel,owner_id,scopes,active,version) VALUES(?,?,?,?,1,1)",
                            (identity_hash(ident),ident.channel,1,json.dumps(sorted(SCOPES))))
        self.db.commit()
        self.stack.enter_context(patch.object(runtime.models,"enabled",return_value=True))
        self.stack.enter_context(patch.object(runtime.cap,"enabled",return_value=True))
        self.stack.enter_context(patch.object(runtime.models,"catalog",return_value={"fast":{}}))
        self.stack.enter_context(patch.object(runtime.models,"limit",return_value=10))
        self.stack.enter_context(patch.object(runtime,"config_hash",return_value="fixture"))
        self.stack.enter_context(patch.object(runtime.workflows,"enabled",return_value=False))
        self.stack.enter_context(patch.object(runtime.models,"write_allowed",return_value=True))

    def create(self,token="fixture-a",rid="synthetic-create-0001"):
        return self.core.create_mission(token,rid,"Synthetic owner goal")

    def test_create_resume_and_dedupe_without_telegram_delivery(self):
        a=self.create()
        b=self.create("fixture-b")
        self.assertEqual(a["id"],b["id"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM agent_missions").fetchone()[0],1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM processed_updates").fetchone()[0],0)
        with self.db:
            m=self.core.desk.row(int(a["id"]))
            self.core.desk.prompt(m,"wait_question","Synthetic clarification")
        card=self.core.get_mission("fixture-b",a["id"])
        self.assertIsNone(self.core.desk.delivered(self.core.desk.row(int(a["id"]))))
        done=self.core.append_clarification("fixture-b","synthetic-answer-0001",a["id"],
                    card["version"],card["prompt"]["binding"],"New synthetic constraint")
        result=self.core.get_mission("fixture-a",a["id"])
        self.assertEqual(result["id"],done["id"])
        self.assertEqual(result["version"],done["version"])
        self.assertNotEqual(card["version"],done["version"])
        self.assertEqual(json.loads(self.core.desk.row(int(a["id"]))["context"])[0]["owner_answer"],"New synthetic constraint")
        with self.assertRaises(CoreRejected):
            self.core.append_clarification("fixture-a","synthetic-answer-0002",a["id"],
                    card["version"],card["prompt"]["binding"],"Stale")
        self.assertEqual(self.core.append_clarification("fixture-a","synthetic-answer-0001",a["id"],
                    card["version"],card["prompt"]["binding"],"New synthetic constraint")["id"],a["id"])

    def test_approval_is_shared_exact_and_no_delivery_required(self):
        a=self.create("fixture-b")
        with self.db:
            self.core.desk.set(int(a["id"]),"plan",tier="fast")
        self.core.desk.propose_tool(self.core.desk.row(int(a["id"])),[],"task_create",
                                    {"assignee":"Synthetic","summary":"Synthetic action"})
        card=self.core.get_mission("fixture-a",a["id"])
        self.assertEqual(card["status"],"wait_approval")
        self.assertIsNone(self.core.desk.delivered(self.core.desk.row(int(a["id"]))))
        action=next(x["action"] for x in card["prompt"]["actions"] if ":run:" in x["action"])
        result=self.core.decide("fixture-a","synthetic-approve-001",a["id"],card["version"],card["prompt"]["binding"],action)
        self.assertEqual(result["status"],"execute")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM agent_step_approvals").fetchone()[0],1)
        self.assertEqual(self.core.get_mission("fixture-b",a["id"])["version"],result["version"])
        with self.assertRaises(CoreRejected):
            self.core.decide("fixture-b","synthetic-approve-002",a["id"],card["version"],card["prompt"]["binding"],action)
        self.core.decide("fixture-b","synthetic-approve-001",a["id"],card["version"],card["prompt"]["binding"],action)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM agent_step_approvals").fetchone()[0],1)

    def test_owner_binding_scopes_and_request_conflict(self):
        a=self.create()
        for token in ("fixture-staff","invalid"):
            with self.assertRaises(CoreRejected):
                self.core.get_mission(token,a["id"])
        with self.assertRaises(CoreRejected):
            self.core.create_mission("fixture-b","synthetic-create-0001","Different goal")
        with self.db:
            self.db.execute("UPDATE owner_adapter_bindings SET scopes=? WHERE channel='telegram'",
                            (json.dumps(["mission:read"]),))
        self.assertEqual(self.core.get_mission("fixture-b",a["id"])["id"],a["id"])
        with self.assertRaises(CoreRejected):
            self.create("fixture-b","synthetic-create-0002")
        with self.db:
            self.db.execute("UPDATE owner_adapter_bindings SET active=0 WHERE channel='telegram'")
        with self.assertRaises(CoreRejected):
            self.core.get_mission("fixture-b",a["id"])


    def test_verified_identity_does_not_auto_enroll(self):
        # Only synthetic identities in the TemporaryDirectory fixture.
        with self.db:
            self.db.execute("DELETE FROM owner_adapter_bindings")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM owner_adapter_bindings").fetchone()[0],0)
        for _ in range(2):
            with self.assertRaisesRegex(CoreRejected,"owner_binding_required"):
                self.core.list_missions("fixture-a")
            with self.assertRaisesRegex(CoreRejected,"owner_binding_required"):
                self.create("fixture-a")
        for table in ("owner_adapter_bindings","owner_adapter_requests","agent_missions"):
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM "+table).fetchone()[0],0)

    def test_binding_conflicts_fail_closed(self):
        key=identity_hash(self.identities["fixture-a"])
        for column,value in (("owner_id",2),("channel","telegram"),("active",0)):
            with self.subTest(column=column):
                with self.db:
                    self.db.execute("UPDATE owner_adapter_bindings SET "+column+"=? WHERE identity_hash=?",(value,key))
                with self.assertRaisesRegex(CoreRejected,"owner_binding_required"):
                    self.core.list_missions("fixture-a")
                with self.db:
                    self.db.execute("UPDATE owner_adapter_bindings SET owner_id=1,channel='chatgpt',active=1 WHERE identity_hash=?",(key,))
        for scope in ("{}", "null", '["mission:read","unknown:scope"]', "[]"):
            with self.subTest(scope=scope):
                with self.db:
                    self.db.execute("UPDATE owner_adapter_bindings SET scopes=? WHERE identity_hash=?",(scope,key))
                with self.assertRaisesRegex(CoreRejected,"scope_denied"):
                    self.core.list_missions("fixture-a")

    def test_revocation_precedes_idempotent_request_lookup(self):
        self.create()
        key=identity_hash(self.identities["fixture-a"])
        with self.db:
            self.db.execute("UPDATE owner_adapter_bindings SET active=0,version=version+1 WHERE identity_hash=?",(key,))
        with self.assertRaisesRegex(CoreRejected,"owner_binding_required"):
            self.create()
        with self.assertRaisesRegex(CoreRejected,"owner_binding_required"):
            self.core.list_missions("fixture-a")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM agent_missions").fetchone()[0],1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM owner_adapter_requests").fetchone()[0],1)
