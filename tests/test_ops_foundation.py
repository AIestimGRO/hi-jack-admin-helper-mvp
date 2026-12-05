import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock
import pytest

from ops_agent import event_bus, foundation_runtime, memory_journal, api_budget
from ops_agent.resilience import Breaker, CircuitOpen, connection, guarded
from ops_agent.core import Store,Settings,OperationsAgent

def test_transactional_event_and_subscription(tmp_path):
    store=Store(tmp_path/"ops.sqlite")
    with store.conn:
        foundation_runtime.install(store.conn)
    try:
        with store.conn:
            store.record_update(71)
            store.queue("test",123,"PRIVATE TEXT")
            raise RuntimeError("simulate crash before commit")
    except RuntimeError:
        pass
    assert store.conn.execute("SELECT COUNT(*) FROM foundation_events").fetchone()[0]==0
    with store.conn:
        assert store.record_update(71)
        assert not store.record_update(71)
        oid=store.queue("test",123,"PRIVATE TEXT")
        assert store.queue("test",123,"PRIVATE TEXT")==oid
    store.sent(oid,100)
    assert store.conn.execute("SELECT COUNT(*) FROM foundation_events").fetchone()[0]==3
    assert "PRIVATE TEXT" not in repr([tuple(r) for r in store.conn.execute("SELECT * FROM foundation_events")])
    foundation_runtime.drain(store)
    assert store.conn.execute("SELECT COUNT(*) FROM foundation_deliveries WHERE state='done'").fetchone()[0]==3
    assert store.conn.execute("SELECT SUM(count) FROM foundation_metrics").fetchone()[0]==3
    foundation_runtime.drain(store)
    assert store.conn.execute("SELECT SUM(count) FROM foundation_metrics").fetchone()[0]==3

def test_bus_crash_lease_backoff_dlq_and_replay(tmp_path):
    db=sqlite3.connect(tmp_path/"bus.sqlite")
    with db:
        event_bus.schema(db)
        event_bus.subscribe(db,"one","test.event")
        first=event_bus.publish(db,"key","test.event",1,{"state":"ready"})
        assert event_bus.publish(db,"key","test.event",1,{"state":"ready"})==first
        with pytest.raises(ValueError):
            event_bus.publish(db,"key","test.event",2)
        event_bus.subscribe(db,"two","test.event",replay=True)
    lost=event_bus.claim(db,"one",now=0,lease_seconds=10)
    db.close()
    db=sqlite3.connect(tmp_path/"bus.sqlite")
    assert event_bus.claim(db,"one",now=9) is None
    for attempt in range(2,6):
        e=event_bus.claim(db,"one",now=attempt*1000)
        assert e["attempt"]==attempt
        with db:
            assert not event_bus.ack(db,"one",lost)
            assert event_bus.fail(db,"one",e,now=attempt*1000)
    assert event_bus.claim(db,"one",now=10000) is None
    assert db.execute("SELECT state FROM foundation_deliveries WHERE consumer='one'").fetchone()[0]=="dead"
    assert event_bus.claim(db,"two",now=0)["id"]==first

def test_worker_claim_is_exclusive_under_concurrent_consumers(tmp_path):
    path=tmp_path/"concurrent.sqlite"
    with sqlite3.connect(path) as db:
        event_bus.schema(db)
        event_bus.subscribe(db,"one","test.event")
        for i in range(40):
            event_bus.publish(db,f"e:{i}","test.event",i)
    def consume():
        db=sqlite3.connect(path,timeout=10)
        output=[]
        while (e:=event_bus.claim(db,"one")) is not None:
            output.append(e["id"])
            with db:
                assert event_bus.ack(db,"one",e)
        db.close()
        return output
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids=[i for xs in pool.map(lambda _:consume(),range(4)) for i in xs]
    assert len(ids)==len(set(ids))==40

def test_circuit_open_half_open_single_probe_and_stale_completion(tmp_path,monkeypatch):
    monkeypatch.setenv("HJOPS_FOUNDATION_DB",str(tmp_path/"f.sqlite"))
    now=[100.0]
    b=Breaker("test",threshold=2,cooldown=10,clock=lambda:now[0])
    stale=b.before()
    b.after(b.before(),"failure")
    b.after(b.before(),"failure")
    b.after(stale,"ok")
    with pytest.raises(CircuitOpen):
        b.before()
    now[0]=111
    probe=b.before()
    with pytest.raises(CircuitOpen):
        Breaker("test",threshold=2,cooldown=10,clock=lambda:now[0]).before()
    b.after(probe,"ok")
    assert b.before()[1] is None
    assert Breaker("other",clock=lambda:now[0]).before()[1] is None

def test_guard_no_retry_and_does_not_open_for_invalid_input(tmp_path,monkeypatch):
    monkeypatch.setenv("HJOPS_FOUNDATION_DB",str(tmp_path/"f.sqlite"))
    monkeypatch.setenv("HJOPS_CIRCUIT_BREAKER_ENABLED","true")
    call=Mock(side_effect=TimeoutError())
    for _ in range(3):
        with pytest.raises(TimeoutError):
            guarded("miniapp_write",call)
    with pytest.raises(CircuitOpen):
        guarded("miniapp_write",call)
    assert call.call_count==3
    for _ in range(5):
        with pytest.raises(ValueError):
            guarded("other",lambda: (_ for _ in ()).throw(ValueError()))
    assert guarded("other",lambda:42)==42

def budget_env(tmp_path,monkeypatch):
    monkeypatch.setenv("HJOPS_FOUNDATION_DB",str(tmp_path/"f.sqlite"))
    monkeypatch.setenv("HJOPS_API_BUDGET_ENABLED","true")
    monkeypatch.setenv("HJOPS_API_RATES_JSON",json.dumps({"fake":{"input_per_million":"1","output_per_million":"1"}}))
    monkeypatch.setenv("HJOPS_API_DAILY_USD","0.02")
    monkeypatch.setenv("HJOPS_API_MONTHLY_USD","0.02")

def test_api_reservation_blocks_before_model_and_preserves_ambiguous_cost(tmp_path,monkeypatch):
    budget_env(tmp_path,monkeypatch)
    raw=Mock()
    raw.with_options.return_value=raw
    raw.responses.create.side_effect=TimeoutError()
    client=api_budget.wrap(raw)
    for _ in range(3):
        with pytest.raises(TimeoutError):
            client.responses.create(model="fake",input="hello",max_output_tokens=100)
    # Three reservations ~4200 microdollars each; fourth can fit, fifth cannot.
    with pytest.raises(TimeoutError):
        client.responses.create(model="fake",input="hello",max_output_tokens=100)
    with pytest.raises(api_budget.BudgetExceeded):
        client.responses.create(model="fake",input="hello",max_output_tokens=100)
    assert raw.responses.create.call_count==4
    with connection() as db:
        assert db.execute("SELECT COUNT(*) FROM api_usage WHERE status='reserved'").fetchone()[0]==4

def test_api_settle_and_parallel_budget(tmp_path,monkeypatch):
    budget_env(tmp_path,monkeypatch)
    raw=Mock()
    raw.with_options.return_value=raw
    raw.responses.create.return_value=SimpleNamespace(usage=SimpleNamespace(input_tokens=20,output_tokens=10))
    api_budget.wrap(raw).responses.create(model="fake",input="hello",max_output_tokens=100)
    with connection() as db:
        assert db.execute("SELECT charged,status FROM api_usage").fetchone()==(30,"settled")
    def reserve():
        try:
            return api_budget.reserve("fake","responses",6000)
        except api_budget.BudgetExceeded:
            return None
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids=list(pool.map(lambda _:reserve(),range(8)))
    assert sum(i is not None for i in ids)==3
    with connection() as db:
        assert db.execute("SELECT SUM(charged) FROM api_usage").fetchone()[0]==18030

def test_memory_versions_feedback_and_delete(tmp_path):
    store=Store(tmp_path/"ops.sqlite")
    settings=Settings(owner_user_id=456,operations_chat_ids=frozenset({-100}))
    db=store.conn
    db.execute("CREATE TABLE knowledge(key TEXT PRIMARY KEY,value TEXT,approved_by INTEGER,updated_at TEXT)")
    with db:
        memory_journal.install(db)
        db.execute("INSERT INTO knowledge VALUES('rule','Original approved rule',456,CURRENT_TIMESTAMP)")
        db.execute("UPDATE knowledge SET value='New approved rule' WHERE key='rule'")
        memory_journal.evidence(db,"rule","New approved rule",4)
        assert "candidate:4" in memory_journal.command(settings,store,"/memory_versions rule")
        assert "Восстановлена" in memory_journal.command(settings,store,"/memory_restore 1")
        assert db.execute("SELECT value FROM knowledge").fetchone()[0]=="Original approved rule"
        memory_journal.command(settings,store,"/lesson_feedback 1 helpful Verified result")
        assert db.execute("SELECT COUNT(*) FROM foundation_memory_feedback").fetchone()[0]==1
        db.execute("DELETE FROM knowledge WHERE key='rule'")
        assert db.execute("SELECT COUNT(*) FROM foundation_memory_versions").fetchone()[0]==0
        assert db.execute("SELECT COUNT(*) FROM foundation_memory_feedback").fetchone()[0]==0

def test_full_agent_event_runtime_and_backup(tmp_path,monkeypatch):
    monkeypatch.setenv("HJOPS_FOUNDATION_ENABLED","true")
    settings=Settings(owner_user_id=456,operations_chat_ids=frozenset({-100}),sending_enabled=True)
    store=Store(tmp_path/"ops.sqlite")
    agent=OperationsAgent(settings,store)
    agent.process({"update_id":1,"message":{"message_id":1,"chat":{"type":"private","id":456},"from":{"id":456},"text":"/events"}})
    assert store.conn.execute("SELECT COUNT(*) FROM foundation_events").fetchone()[0]>=2
    foundation_runtime.tick(agent)
    backup=sqlite3.connect(tmp_path/"restored.sqlite")
    store.conn.backup(backup)
    assert backup.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
    assert backup.execute("SELECT COUNT(*) FROM foundation_events").fetchone()[0]==store.conn.execute("SELECT COUNT(*) FROM foundation_events").fetchone()[0]
    assert backup.execute("SELECT SUM(count) FROM foundation_metrics").fetchone()[0]>=2
    backup.close()

def test_actual_process_exit_and_event_recovery(tmp_path):
    import subprocess
    import sys
    path=tmp_path/"crash.sqlite"
    with sqlite3.connect(path) as db:
        event_bus.schema(db)
        event_bus.subscribe(db,"one","test.event")
        event_bus.publish(db,"crash","test.event",1)
    code="import sqlite3,os,sys; from ops_agent.event_bus import claim; db=sqlite3.connect(sys.argv[1]); assert claim(db,'one',now=10,lease_seconds=5); os._exit(73)"
    result=subprocess.run([sys.executable,"-c",code,str(path)],timeout=15)
    assert result.returncode==73
    with sqlite3.connect(path) as db:
        assert event_bus.claim(db,"one",now=14) is None
        e=event_bus.claim(db,"one",now=16)
        assert e["attempt"]==2
        assert event_bus.ack(db,"one",e)

def test_stock_projection_requires_fresh_monotone_data():
    from datetime import datetime,timedelta,timezone
    now=datetime(2026,12,3,12,tzinfo=timezone.utc)
    catalog={"products":[{"productId":"p","name":"Water","type":"GOODS","defaultMinimumStoreBalanceLevel":10}],"stores":[{"id":"s","name":"Store"}]}
    def stock(q):return {"stock":[{"productId":"p","storeId":"s","quantity":q}]}
    samples=[(now-timedelta(hours=24),stock(40)),(now-timedelta(hours=12),stock(30)),(now,stock(20))]
    assert foundation_runtime.stock_projection(catalog,samples,now)[0][0]==12
    assert not foundation_runtime.stock_projection(catalog,samples,now+timedelta(hours=17))
    assert not foundation_runtime.stock_projection(catalog,[samples[0],(samples[1][0],stock(50)),samples[2]],now)

def test_learning_requires_unchanged_source(tmp_path,monkeypatch):
    import hashlib
    monkeypatch.setenv("HJOPS_FOUNDATION_ENABLED","true")
    settings=Settings(owner_user_id=456,operations_chat_ids=frozenset({-100}),multichat_enabled=True,sending_enabled=True)
    store=Store(tmp_path/"ops.sqlite")
    agent=OperationsAgent(settings,store)
    db=store.conn
    with db:
        db.execute("INSERT INTO observations(chat_id,message_id,role,body) VALUES(-100,5,'operations','Original')")
        data=json.dumps([{"chat_id":-100,"message_id":5,"body_hash":hashlib.sha256(b"Original").hexdigest()}])
        db.execute("INSERT INTO knowledge_candidates(digest,key,value,evidence_json) VALUES('a','rule','Approved test rule',?)",(data,))
        db.execute("UPDATE observations SET body='Edited'")
        answer=agent.multichat.review(1,True,456)
        assert "Источник" in answer and db.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0]==0


def test_risk_change_dedup_persists_and_preserves_delivery(tmp_path):
    from ops_agent.bot import delivery_schema,record_delivery_failure,TelegramError
    s=Store(tmp_path/"risk.sqlite")
    with s.conn:
        foundation_runtime.install(s.conn)
        delivery_schema(s)
        oid=s.queue("original",-100,"PRIVATE MESSAGE")
        row=s.conn.execute("SELECT * FROM outgoing WHERE id=?",(oid,)).fetchone()
        record_delivery_failure(s,row,TelegramError("error",code=400,category="missing_reply"))
        problems=foundation_runtime.risks(s.conn)
        assert any("Доставка #"+str(oid) in x and "missing_reply" in x for x in problems)
        assert "PRIVATE MESSAGE" not in repr(problems)
        foundation_runtime.notify_risk_changes(s,123,problems)
    s.conn.close()
    s=Store(tmp_path/"risk.sqlite")
    with s.conn:
        foundation_runtime.notify_risk_changes(s,123,foundation_runtime.risks(s.conn))
        assert s.conn.execute("SELECT COUNT(*) FROM outgoing WHERE event_key LIKE 'foundation-risk-change:%'").fetchone()[0]==1
        assert s.conn.execute("SELECT terminal FROM delivery_failures WHERE outgoing_id=?",(oid,)).fetchone()[0]==1
        s.sent(oid,777)
        foundation_runtime.notify_risk_changes(s,123,foundation_runtime.risks(s.conn))
        assert s.conn.execute("SELECT COUNT(*) FROM outgoing WHERE event_key LIKE 'foundation-risk-change:%'").fetchone()[0]==2
    s.conn.close()

def test_risk_budget_fluctuations_do_not_spam(tmp_path):
    s=Store(tmp_path/"risk.sqlite")
    with s.conn:
        foundation_runtime.notify_risk_changes(s,123,["API: дневной бюджет — 0.8100/1.0000 USD (локальная оценка)."])
        foundation_runtime.notify_risk_changes(s,123,["API: дневной бюджет — 0.9900/1.0000 USD (локальная оценка)."])
        assert s.conn.execute("SELECT COUNT(*) FROM outgoing WHERE event_key LIKE 'foundation-risk-change:%'").fetchone()[0]==1
    s.conn.close()


def test_failed_risk_notification_does_not_generate_alert_loop(tmp_path):
    from ops_agent.bot import delivery_schema,record_delivery_failure,TelegramError
    s=Store(tmp_path/"risk.sqlite")
    with s.conn:
        foundation_runtime.install(s.conn)
        delivery_schema(s)
        oid=s.queue("foundation-risk:old",123,"Old notice")
        row=s.conn.execute("SELECT * FROM outgoing WHERE id=?",(oid,)).fetchone()
        record_delivery_failure(s,row,TelegramError("error",code=403,category="blocked"))
        assert not any("Доставка #"+str(oid) in x for x in foundation_runtime.risks(s.conn))
        assert s.conn.execute("SELECT terminal FROM delivery_failures WHERE outgoing_id=?",(oid,)).fetchone()[0]==1
    s.conn.close()
