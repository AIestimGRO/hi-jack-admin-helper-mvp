"""Unified release routing: both independently developed desks remain reachable."""
from unittest.mock import Mock
from ops_agent.core import OperationsAgent, Settings, Store

def message(n,chat,user,text):
    return {"update_id":n,"message":{"message_id":n,"chat":{"id":chat,"type":"private" if chat==user else "supergroup"},"from":{"id":user,"is_bot":False},"text":text}}

def test_private_dispatch_preserves_jackside_and_intelligence(tmp_path,monkeypatch):
    monkeypatch.setenv("HJOPS_IIKO_ENABLED","false")
    monkeypatch.setenv("HJOPS_JACKSIDE_ENABLED","false")
    settings=Settings(owner_user_id=101,operations_chat_ids=frozenset({-100}),sending_enabled=True,multichat_enabled=True)
    store=Store(tmp_path/"ops.sqlite")
    a=OperationsAgent(settings,store)
    a.jackside.command=Mock(side_effect=lambda text:"JACKSIDE_TEST" if text=="/jackside" else None)
    a.process(message(1,101,101,"/jackside"))
    a.process(message(2,101,101,"/people"))
    a.process(message(3,101,101,"/media_status"))
    a.process(message(4,101,101,"/iiko"))
    a.process(message(5,-100,202,"/jackside"))
    replies={r["event_key"]:r["text"] for r in store.pending_outgoing()}
    assert replies["owner-response:1"]=="JACKSIDE_TEST"
    assert "Ислам" in replies["owner-response:2"]
    assert "Vision & Voice" in replies["owner-response:3"]
    assert "выключена" in replies["owner-response:4"]
    assert a.jackside.command.call_count==1
    assert all(r["target_chat_id"]==101 for r in store.pending_outgoing())
    store.conn.close()
