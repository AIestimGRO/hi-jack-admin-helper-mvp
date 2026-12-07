"""Presentation-only approval regression tests: no network or writes outside test DB."""
import json
import sqlite3
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ops_agent.agent_runtime import MissionDesk, schema, pack, hash_value, ToolBlocked


class TestTournamentApprovalCard(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory=sqlite3.Row
        schema(self.db)
        self.desk=MissionDesk.__new__(MissionDesk)
        self.desk.db=self.db
        self.desk.s=SimpleNamespace(owner_user_id=17)
        self.desk.notify=Mock(return_value=501)
        now=time.time()
        self.db.execute("""INSERT INTO agent_missions(id,actor,goal,status,config_hash,budget,created,updated)
            VALUES(1,17,'создать турнир','plan','test',100,?,?)""",(now,now))
        self.draft={"source_id":133,"started_at":"2026-12-21T19:10:00+03:00","fields":{
            "title":"FREE ROLL!","location":"Люсиновская 53 к2","max_participants":40,
            "max_waitlist":10,"buy_in":0,"currency":"RUB","registerable":True,
            "rating_month":None,"general_rules":"Правила","features":"Особенности","icon":"icon.svg"}}
        self.db.execute("INSERT INTO agent_schedule_previews VALUES(?,?,?,?,?,?)",
            (76,1,pack({"source_id":133}),pack(self.draft),"f"*64,now))

    def propose(self):
        with patch("ops_agent.agent_runtime.models.write_allowed",return_value=True):
            self.desk.propose_tool(self.desk.row(1),[],"tournament_create",{"preview_step":76})
        m=self.desk.row(1)
        step=self.db.execute("SELECT * FROM agent_steps WHERE id=?",(m["active_step"],)).fetchone()
        return m,step

    def test_exact_card_and_buttons(self):
        m,step=self.propose()
        _,_,text,markup=self.desk.notify.call_args.args
        self.assertEqual(text,self.desk.approval_text(m,step))
        for visible in ("FREE ROLL!", "21 декабря 2026, понедельник","19:10 МСК",
                        "40 + 10 резерв","0 ₽ (бесплатно)","Люсиновская 53 к2","№133"):
            self.assertIn(visible,text)
        for technical in ("preview_step","tournament_create","миссия #","f"*64):
            self.assertNotIn(technical,text)
        self.assertEqual(markup["inline_keyboard"][0][0]["text"],"Создать турнир")
        self.assertEqual(markup["inline_keyboard"][0][0]["callback_data"],"ag6:run:1:1")
        self.assertEqual(m["prompt_hash"],hash_value({"text":text,"markup":markup,"approval_digest":self.desk.approval_digest(m,step)}))

    def test_current_legacy_and_tampered_text(self):
        m,step=self.propose()
        new=self.desk.approval_text(m,step)
        old=self.desk.approval_text(m,step,legacy=True)
        self.assertIn("Хеш согласованного образца",old)
        self.assertTrue(self.desk.approval_text_matches(m,step,new))
        self.assertTrue(self.desk.approval_text_matches(m,step,old))
        self.assertFalse(self.desk.approval_text_matches(m,step,new.replace("40 +","41 +")))
        self.assertFalse(self.desk.approval_text_matches(m,step,old.replace("f"*64,"a"*64)))
        before=self.desk.approval_digest(m,step)
        self.draft["fields"]["max_participants"]=41
        self.db.execute("UPDATE agent_schedule_previews SET draft=? WHERE step_id=76",(pack(self.draft),))
        self.assertNotEqual(before,self.desk.approval_digest(m,step))
        self.assertFalse(self.desk.approval_text_matches(m,step,new))
        self.assertFalse(self.desk.approval_text_matches(m,step,old))

    def test_decide_rejects_modified_card_and_preserves_digest(self):
        m,step=self.propose()
        text=self.desk.approval_text(m,step)
        self.desk.delivered=Mock(return_value={"text":text+"!"})
        with patch("ops_agent.agent_runtime.models.write_allowed",return_value=True), \
             patch("ops_agent.agent_runtime.models.catalog",return_value={}), \
             patch("ops_agent.agent_runtime.config_hash",return_value="test"):
            self.assertFalse(self.desk.decide(m,"run"))
            self.assertIsNone(self.db.execute("SELECT * FROM agent_step_approvals").fetchone())
            self.desk.delivered.return_value={"text":text}
            self.assertTrue(self.desk.decide(m,"run"))
        approval=self.db.execute("SELECT * FROM agent_step_approvals").fetchone()
        self.assertEqual(approval["digest"],self.desk.approval_digest(m,step))
        self.assertEqual(self.desk.row(1)["status"],"execute")

    def test_delivered_card_binds_hidden_parameters(self):
        m,step=self.propose()
        _,_,text,markup=self.desk.notify.call_args.args
        self.db.execute("""CREATE TABLE IF NOT EXISTS outgoing(
            id INTEGER PRIMARY KEY,target_chat_id INTEGER,sent_message_id INTEGER,
            reply_markup_json TEXT,text TEXT)""")
        self.db.execute("INSERT INTO outgoing(id,target_chat_id,sent_message_id,reply_markup_json,text) VALUES(?,?,?,?,?)",
            (501,17,701,pack(markup),text))
        self.assertIsNotNone(self.desk.delivered(m))
        self.draft["fields"]["icon"]="another.svg"
        self.db.execute("UPDATE agent_schedule_previews SET draft=?,preview_hash=? WHERE step_id=76",(pack(self.draft),"a"*64))
        self.assertEqual(self.desk.approval_text(m,step),text)
        self.assertIsNone(self.desk.delivered(m))

    def test_unknown_business_field_is_not_hidden(self):
        self.draft["fields"]["new_parameter"]=True
        with self.assertRaises(ToolBlocked):
            self.desk.schedule_approval_card(self.draft)

    def test_paid_and_closed_registration(self):
        self.draft["fields"].update(buy_in=1500,registerable=False,rating_month="2026-12-01")
        text=self.desk.schedule_approval_card(self.draft)
        self.assertIn("1 500 ₽",text)
        self.assertIn("Регистрация: закрыта",text)
        self.assertIn("2026-12-01",text)
        self.assertNotIn("бесплатно",text)
