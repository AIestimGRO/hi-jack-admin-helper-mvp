from datetime import datetime, timedelta, timezone

import pytest

from ops_agent.iiko_storage import InventoryStore, collect_inventory

ORG = "test-org"
AT = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)


def data(quantity=10):
    return {
        "stores": [{"id": "s1", "name": "Bar", "deleted": False}],
        "units": [{"id": "u1", "name": "unit"}],
        "products": [{"productId": "p1", "name": "Water", "amountUnitId": "u1",
                      "isDeleted": False, "createdByUserId": "private-user"}],
        "stock": [{"organizationId": ORG, "storeId": "s1", "productId": "p1",
                   "quantity": quantity, "costSum": 10, "details": {"private": "omit"}}],
    }


@pytest.fixture
def store(tmp_path):
    instance = InventoryStore(tmp_path / "private" / "inventory.sqlite")
    yield instance
    instance.close()


def test_save_and_read_curated_data(store):
    assert store.latest(ORG) is None
    sid, created = store.save(ORG, AT, data())
    assert created
    latest = store.latest(ORG)
    assert latest["id"] == sid
    assert latest["datasets"]["stock"][0]["quantity"] == 10
    assert "details" not in latest["datasets"]["stock"][0]
    assert "createdByUserId" not in latest["datasets"]["products"][0]
    assert store.latest("other") is None


def test_repeated_snapshot_idempotent(store):
    first = store.save(ORG, AT, data())
    assert store.save(ORG, AT, data()) == (first[0], False)
    assert store.conn.execute("SELECT COUNT(*) FROM inventory_snapshots").fetchone()[0] == 1


def test_history_and_conflicting_timestamp(store):
    store.save(ORG, AT, data())
    with pytest.raises(ValueError):
        store.save(ORG, AT, data(8))
    store.save(ORG, AT + timedelta(hours=12), data(8))
    assert store.latest(ORG)["datasets"]["stock"][0]["quantity"] == 8
    assert store.conn.execute("SELECT COUNT(*) FROM inventory_snapshots").fetchone()[0] == 2
    assert store.conn.execute("SELECT COUNT(*) FROM inventory_rows").fetchone()[0] == 8


@pytest.mark.parametrize("kind", ["missing", "duplicate", "wrong_org", "bad_json"])
def test_invalid_snapshot_preserves_previous(store, kind):
    store.save(ORG, AT, data())
    invalid = data(8)
    if kind == "missing":
        del invalid["products"]
    elif kind == "duplicate":
        invalid["stock"].append(invalid["stock"][0])
    elif kind == "wrong_org":
        invalid["stock"][0]["organizationId"] = "other"
    else:
        invalid["stock"][0]["quantity"] = float("nan")
    with pytest.raises(ValueError):
        store.save(ORG, AT + timedelta(hours=12), invalid)
    assert store.latest(ORG)["datasets"]["stock"][0]["quantity"] == 10
    assert store.conn.execute("SELECT COUNT(*) FROM inventory_snapshots").fetchone()[0] == 1


def test_transaction_rolls_back(store):
    store.save(ORG, AT, data())
    store.conn.execute("CREATE TRIGGER reject_stock BEFORE INSERT ON inventory_rows "
                       "WHEN NEW.kind='stock' BEGIN SELECT RAISE(ABORT,'test failure'); END")
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        store.save(ORG, AT + timedelta(hours=12), data(8))
    assert store.conn.execute("SELECT COUNT(*) FROM inventory_snapshots").fetchone()[0] == 1
    assert store.conn.execute("SELECT COUNT(*) FROM inventory_rows").fetchone()[0] == 4


def test_database_requires_private_directory(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    shared.chmod(0o755)
    with pytest.raises(ValueError):
        InventoryStore(shared / "inventory.sqlite")


class FakeClient:
    def read(self, path, payload):
        if path == "/api/1/organizations":
            return {"organizations": [{"id": ORG}]}
        assert path == "/api/inventory/v2/storages/list"
        return {"stores": data()["stores"]}

    def pages(self, path, payload, *, key):
        assert key == "entities"
        return data()["units"]

    def products(self):
        return data()["products"]

    def stock(self, org, at):
        assert org == ORG and at == AT
        return data()["stock"]


def test_collect_inventory():
    assert collect_inventory(FakeClient(), ORG, AT) == data()
    with pytest.raises(ValueError):
        collect_inventory(FakeClient(), "unknown", AT)
