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

    def test_schedule_is_one_mission_with_shared_id_and_duplicate_check(self):
        from datetime import datetime, timedelta
        from ops_agent.jackclub.engine import MSK
        day = (datetime.now(MSK).date() + timedelta(days=5)).isoformat()
        args = ("fixture-a", "owner-schedule-test-1", "FREE ROLL!", day, "19:10")
        a = self.core.prepare_tournament(*args)
        self.assertIn("19:10", a["goal"])
        self.assertIn(day, a["goal"])
        self.assertEqual(self.core.prepare_tournament(*args)["id"], a["id"])
        self.assertEqual(self.core.get_mission("fixture-b", a["id"])["version"], a["version"])
        with self.assertRaises(CoreRejected):
            self.core.prepare_tournament(*args[:-1], "35:00")

    def test_rating_version_and_owner_queue_have_no_customer_contacts_or_implicit_publish(self):
        from unittest.mock import Mock
        from ops_agent.jackclub import desk
        from test_jackclub_owner_winner import sample
        archive, payload, users, _ = sample()
        reader = Mock()
        reader.pages.return_value = users
        self.stack.enter_context(patch.object(desk, "config", return_value=(-1, -2, 2, {1})))
        self.stack.enter_context(patch.object(desk.ClubDesk, "archive", return_value=archive))
        self.stack.enter_context(patch("ops_agent.agent_tools.DomainTools.read_client", return_value=reader))
        self.stack.enter_context(patch.dict("os.environ", {"HJOPS_RATING_WORKER_ENABLED": "true"}))
        jc = desk.ClubDesk(self.settings, self.store, None)
        with self.db:
            jc.create("rating", "blocked", payload, 1)
        with self.assertRaises(CoreRejected):
            self.core.rating_report("fixture-staff", 51)
        reader.pages.assert_not_called()
        report = self.core.rating_report("fixture-a", 51)
        self.assertFalse(report["publication_verified"])
        self.assertNotIn("publication_confirmation", report)
        self.assertIn("Nick1", str(report))
        for u in users:
            self.assertNotIn(u["phone"], str(report))
        rid = "fixture-winner-0001"
        data = {"version": report["version"], "mode": "missing_winner", "moved": "Nick1", "anchor": ""}
        with self.assertRaises(CoreRejected):
            self.core.rating_action("fixture-a", rid, 51, "correct", dict(data, version="stale"))
        with self.assertRaises(CoreRejected):
            self.core.rating_action("fixture-a", rid, 51, "publish",
                                    {"version": report["version"], "revision": 1, "confirm": "yes"})
        result = self.core.rating_action("fixture-a", rid, 51, "correct", data)
        self.assertEqual(result["state"], "calculating")
        self.assertEqual(result, self.core.rating_action("fixture-a", rid, 51, "correct", data))
        with self.assertRaises(CoreRejected):
            self.core.rating_action("fixture-a", rid, 51, "correct", dict(data, moved="Other"))
        self.assertEqual([x[0] for x in self.db.execute("SELECT kind FROM jc_rating_work")], ["prepare"])
        reader.post.assert_not_called()
