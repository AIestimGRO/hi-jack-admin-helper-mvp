from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
from unittest.mock import patch
import sqlite3
from ops_agent.iiko_scheduler import request_refresh,run_manual_refresh,prepare_refresh
from ops_agent.iiko_analytics import latest
from ops_agent.iiko import IikoError

NOW=datetime(2026,12,8,9,10,1,tzinfo=timezone.utc)

def test_manual_refresh_publishes_both_atomically():
    db=sqlite3.connect(":memory:")
    store=SimpleNamespace(conn=db)
    assert request_refresh(db,"org","r1",NOW)
    assert not request_refresh(db,"org","r2",NOW)
    with patch("ops_agent.iiko_scheduler.collect",side_effect=[{"products":[],"stores":[],"units":[]},{"stock":[]}]) as collect:
        assert run_manual_refresh(store,object(),"org",clock=lambda:NOW)=="ok: catalog and stock"
        assert collect.call_count==2
        assert run_manual_refresh(store,object(),"org",clock=lambda:NOW) is None
    assert latest(db,"org","catalog")[1]==NOW.isoformat()
    assert latest(db,"org","stock")[1]==NOW.isoformat()
    assert not request_refresh(db,"org","r1",NOW)

def test_manual_refresh_failure_never_publishes_partial_catalog():
    db=sqlite3.connect(":memory:")
    store=SimpleNamespace(conn=db)
    assert request_refresh(db,"org","r1",NOW)
    with patch("ops_agent.iiko_scheduler.collect",side_effect=[{"products":[]},IikoError("/api/inventory/v1/stock_balance/list",429)]):
        assert run_manual_refresh(store,object(),"org",clock=lambda:NOW).startswith("failed:")
    assert latest(db,"org","catalog")[1] is None
    assert latest(db,"org","stock")[1] is None
    assert request_refresh(db,"org","r2",NOW+timedelta(seconds=1))
    with patch("ops_agent.iiko_scheduler.collect") as collect:
        assert run_manual_refresh(store,object(),"org",clock=lambda:NOW+timedelta(seconds=1))=="retry cooldown"
        collect.assert_not_called()

def test_manual_refresh_does_not_overwrite_existing_slot():
    db=sqlite3.connect(":memory:")
    store=SimpleNamespace(conn=db)
    assert request_refresh(db,"org","r1",NOW)
    db.execute("INSERT INTO iiko_sync_runs VALUES(?,?,?,?,?,?,?,?,?)",("org","catalog",NOW.isoformat(),"ok",1,NOW.isoformat(),NOW.isoformat(),"{}",None))
    with patch("ops_agent.iiko_scheduler.collect") as collect:
        assert run_manual_refresh(store,object(),"org",clock=lambda:NOW)=="retry cooldown"
        collect.assert_not_called()
