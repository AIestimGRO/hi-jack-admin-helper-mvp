"""Offline release gates: bounded load and storage failure. Never uses production."""
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from ops_agent import event_bus, foundation_runtime
from ops_agent.core import Store

def test_burst_10000_events_four_producers_and_subscriber(tmp_path):
    path=tmp_path/"stress.sqlite"
    store=Store(path)
    with store.conn:
        foundation_runtime.install(store.conn)
    started=time.monotonic()
    def producer(worker):
        db=sqlite3.connect(path,timeout=30)
        try:
            for offset in range(0,2500,100):
                with db:
                    for n in range(offset,offset+100):
                        i=worker*2500+n
                        event_bus.publish(db,f"stress:{i}","task.state",i,{"state":"done"})
        finally:
            db.close()
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(producer,range(4)))
    while store.conn.execute("SELECT 1 FROM foundation_deliveries WHERE state='pending' LIMIT 1").fetchone():
        foundation_runtime.drain(store,limit=500)
    assert store.conn.execute("SELECT COUNT(*) FROM foundation_events").fetchone()[0]==10000
    assert store.conn.execute("SELECT COUNT(*) FROM foundation_deliveries WHERE state='done'").fetchone()[0]==10000
    assert store.conn.execute("SELECT SUM(count) FROM foundation_metrics").fetchone()[0]==10000
    assert store.conn.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
    print(f"BURST: 10000 events, four producers, {time.monotonic()-started:.2f}s")
    store.conn.close()

def test_full_database_rolls_back_business_state_and_event(tmp_path):
    db=sqlite3.connect(tmp_path/"full.sqlite")
    with db:
        db.execute("CREATE TABLE business(id INTEGER PRIMARY KEY, payload BLOB)")
        event_bus.schema(db)
        db.execute("CREATE TRIGGER business_event AFTER INSERT ON business BEGIN INSERT INTO foundation_events(event_key,topic,entity,payload,created) VALUES('full:'||NEW.id,'test.full',NEW.id,'{}',0); END")
        db.execute("INSERT INTO business VALUES(1,zeroblob(100))")
    max_pages=db.execute("PRAGMA page_count").fetchone()[0]
    db.execute(f"PRAGMA max_page_count={max_pages}")
    try:
        with db:
            db.execute("INSERT INTO business VALUES(2,zeroblob(2000000))")
    except sqlite3.OperationalError as exc:
        assert "full" in str(exc).lower()
    else:
        raise AssertionError("Expected SQLite full")
    assert db.execute("SELECT COUNT(*) FROM business").fetchone()[0]==1
    assert db.execute("SELECT COUNT(*) FROM foundation_events").fetchone()[0]==1
    assert db.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
    db.close()
