import json
from datetime import datetime, timedelta, timezone

import pytest

from ops_agent.iiko import IikoError
from ops_agent.iiko_scheduler import latest_slot, run_due
from ops_agent.iiko_storage import InventoryStore

ORG = "test-org"
AT = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)  # 03:00 MSK


class FakeClient:
    def __init__(self):
        self.calls = []
        self.failure = None

    def read(self, path, payload):
        self.calls.append(path)
        if path == "/api/1/organizations":
            return {"organizations": [{"id": ORG}]}
        assert path == "/api/inventory/v2/storages/list"
        return {"stores": [{"id": "s1", "name": "Bar"}]}

    def pages(self, path, payload, *, key):
        self.calls.append("units")
        return [{"id": "u1"}]

    def products(self):
        self.calls.append("products")
        if self.failure:
            raise self.failure
        return [{"productId": "p1"}]

    def stock(self, org, at):
        self.calls.append("stock")
        assert org == ORG
        return [{"organizationId": org, "storeId": "s1", "productId": "p1",
                 "quantity": 5, "details": "not stored"}]


@pytest.fixture
def store(tmp_path):
    instance = InventoryStore(tmp_path / "private" / "inventory.sqlite")
    yield instance
    instance.close()


def run(store, client, at):
    return run_due(store, client, ORG, clock=lambda: at, jobs=("catalog", "stock"))


def test_moscow_slots_and_midnight():
    assert latest_slot("stock", AT).hour == 3
    assert latest_slot("stock", AT - timedelta(seconds=1)).hour == 15
    assert latest_slot("stock", AT + timedelta(hours=12)).hour == 15
    assert latest_slot("catalog", AT + timedelta(hours=12)).hour == 3
    assert latest_slot("catalog", AT - timedelta(seconds=1)).day == 1
    with pytest.raises(ValueError):
        latest_slot("stock", datetime(2026, 12, 2))


def test_morning_runs_both_and_repeat_is_noop(store):
    client = FakeClient()
    result = run(store, client, AT)
    assert all(value.startswith("ok:") for value in result.values())
    assert client.calls.count("products") == 1
    assert client.calls.count("stock") == 1
    client.calls.clear()
    assert run(store, client, AT + timedelta(minutes=5)) == {
        "catalog": "already complete", "stock": "already complete"}
    assert not client.calls


def test_afternoon_only_stock(store):
    client = FakeClient()
    run(store, client, AT)
    client.calls.clear()
    run(store, client, AT + timedelta(hours=12))
    assert client.calls == ["stock"]
    assert store.conn.execute("SELECT COUNT(*) FROM iiko_sync_runs").fetchone()[0] == 3


def test_late_run_uses_real_capture_time(store):
    client = FakeClient()
    run(store, client, AT + timedelta(hours=4))
    slot, requested, payload = store.conn.execute(
        "SELECT slot_at,requested_at,payload FROM iiko_sync_runs WHERE job='stock'").fetchone()
    assert slot == AT.isoformat()
    assert requested == (AT + timedelta(hours=4)).isoformat()
    assert "details" not in json.loads(payload)["stock"][0]


def test_catalog_failure_does_not_stop_stock_and_retry_is_limited(store):
    client = FakeClient()
    client.failure = ValueError("private message")
    result = run(store, client, AT)
    assert result["catalog"] == "failed: ValueError"
    assert result["stock"].startswith("ok:")
    client.calls.clear()
    result = run(store, client, AT + timedelta(minutes=5))
    assert result["catalog"] == "retry cooldown"
    assert not client.calls
    client.failure = None
    result = run(store, client, AT + timedelta(minutes=15))
    assert result["catalog"].startswith("ok:")
    assert "stock" not in client.calls
    assert store.conn.execute("SELECT attempts FROM iiko_sync_runs WHERE job='catalog'").fetchone()[0] == 2


def test_global_rate_limit_stops_other_jobs(store):
    client = FakeClient()
    client.failure = IikoError("/api/nomenclature/v2/product/list", 429)
    result = run(store, client, AT)
    assert "stock" not in result
    assert "stock" not in client.calls
    client.calls.clear()
    assert run(store, client, AT + timedelta(minutes=5)) == {"api": "retry cooldown"}
    assert not client.calls


def test_previous_success_survives_next_slot_failure(store):
    client = FakeClient()
    run(store, client, AT)
    client.failure = ValueError("bad catalog")
    run(store, client, AT + timedelta(days=1))
    records = store.conn.execute("SELECT status,payload FROM iiko_sync_runs "
                                 "WHERE job='catalog' ORDER BY slot_at").fetchall()
    assert records[0][0] == "ok" and records[0][1]
    assert records[1] == ("failed", None)
