"""Shared clarification tests with synthetic private Telegram receipts."""
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent.jackclub import session_dialogue as dialogue

@pytest.fixture
def desk():
    d=SimpleNamespace(cfg=True,s=SimpleNamespace(owner_user_id=456,sending_enabled=True),
                      artem=123,db=sqlite3.connect(":memory:"),store=Mock(),
                      queue=Mock(),accept_report_session=Mock(),get=Mock())
    d.db.row_factory=sqlite3.Row
    d.db.execute("""CREATE TABLE outgoing(id INTEGER PRIMARY KEY,target_chat_id INTEGER,
        sent_message_id INTEGER,sent_at TEXT,event_key TEXT)""")
    d.store.record_update.return_value=True
    d.get.return_value=("rating","blocked",{"revision":2,"artifact":"archive","file_hash":"hash"})
    return d

def envelope(actor,reply=None):
    m={"chat":{"type":"private","id":actor},"from":{"id":actor,"is_bot":False}}
    if reply is not None:
        m["reply_to_message"]={"message_id":reply}
    return m

def proposal(desk,monkeypatch):
    p={"tid":10,"title":"Test","revision":2,"artifact":"archive","file_hash":"hash"}
    monkeypatch.setattr(dialogue,"candidate_reports",lambda *a:([object()],False))
    monkeypatch.setattr(dialogue,"eligible",lambda *a:[(7,p,[1,2],"Дмитрий")])
    assert dialogue.handle(desk,1,envelope(456),456,456,"Дима вылетел, а потом вернулся в игру")
    assert desk.db.execute("SELECT status FROM jc_session_dialogue").fetchone()[0]=="proposed"
    assert {c.args[1] for c in desk.queue.call_args_list}=={123,456}
    desk.accept_report_session.assert_not_called()
    desk.db.execute("INSERT INTO outgoing VALUES(1,123,99,datetime('now'),'jc:session-proposal:1:123')")
    desk.queue.reset_mock()

def test_shared_proposal_confirmed_by_other_reviewer(desk,monkeypatch):
    proposal(desk,monkeypatch)
    assert not dialogue.handle(desk,2,envelope(123),123,123,"Да")
    assert dialogue.handle(desk,3,envelope(123,99),123,123,"Да")
    desk.accept_report_session.assert_called_once_with(7,2,"archive",[1,2],123,
                                                       "Дима вылетел, а потом вернулся в игру")
    row=desk.db.execute("SELECT proposer,decision_by,status FROM jc_session_dialogue").fetchone()
    assert tuple(row)==(456,123,"accepted")
    assert dialogue.handle(desk,4,envelope(123,99),123,123,"Да")
    assert desk.accept_report_session.call_count==1

@pytest.mark.parametrize("mode",["stale","no","unauthorized","forwarded"])
def test_shared_proposal_cannot_be_misapplied(desk,monkeypatch,mode):
    proposal(desk,monkeypatch)
    actor=789 if mode=="unauthorized" else 123
    m=envelope(actor,99)
    if mode=="forwarded":
        m["forward_origin"]={"type":"hidden_user"}
    if mode=="stale":
        desk.get.return_value=("rating","blocked",{"revision":3,"artifact":"new","file_hash":"new"})
    handled=dialogue.handle(desk,2,m,actor,actor,"Нет" if mode=="no" else "Да")
    desk.accept_report_session.assert_not_called()
    expected={"stale":"refused","no":"rejected","unauthorized":"proposed","forwarded":"proposed"}[mode]
    assert desk.db.execute("SELECT status FROM jc_session_dialogue").fetchone()[0]==expected
    assert handled==(mode in ("stale","no"))

def test_ambiguous_proposal_does_not_choose_player(desk,monkeypatch):
    monkeypatch.setattr(dialogue,"candidate_reports",lambda *a:([object()],True))
    p={"tid":10,"revision":2}
    monkeypatch.setattr(dialogue,"eligible",lambda *a:[(7,p,[1,2],"A"),(7,p,[3,4],"B")])
    assert dialogue.handle(desk,1,envelope(456,99),456,456,"Игрок продолжил игру")
    desk.accept_report_session.assert_not_called()
    assert desk.queue.call_args.args[0]=="session-dialogue-unclear:1"

def test_local_name_and_receipt_matching():
    assert dialogue.name_matches("Дмитрий Иванов","Дима вернулся в игру")
    assert not dialogue.name_matches("Артём Петров","Дима вернулся в игру")
    assert not dialogue.name_matches("Дмитрий","Игрок вернулся в игру")
    assert dialogue.NEGATED.search("Дима не продолжил игру")
