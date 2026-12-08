"""Deletion audit regressions: synthetic iiko data, no production actions."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import io
import json
import zipfile

import pytest

from ops_agent import iiko_deletion_audit as audit
from ops_agent.core import Settings, Store
from ops_agent.iiko_feeds import SALES_GROUP, SALES_SUM
from ops_agent.iiko_scheduler import prepare, latest_slot
from ops_agent.filedesk import attachment, FileProblem
from ops_agent.bot import deliver_pending

NOW = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
DAY = "2026-12-07"
ORG = "test-org"


def row(dish, status=audit.ACTIVE, *, order="001", card="0000123456", name="=Example", order_id="order-1", time="2026-12-07T20:00:00", qty=1):
    return {"OpenDate.Typed": DAY, "DishId": dish, "DishName": dish, "DishCategory": "Bar",
            "Storned": "FALSE", "OrderDeleted": audit.ACTIVE, "DeletedWithWriteoff": status,
            "OrderNum": order, "OpenTime": "2026-12-07T19:00:00", "CloseTime": "2026-12-08T01:00:00",
            "Delivery.CustomerName": name, "Delivery.CustomerCardNumber": card, "DishServicePrintTime": time,
            "DishAmountInt": qty, "DishDiscountSumInt": 500, "DishReturnSum": 0, "ProductCostBase.ProductCost": 100,
            "OrderId": order_id, "DishDeleteTime": "2026-12-07T20:01:00" if status == audit.WITH else "",
            "WaiterName": "Waiter"}


class Client:
    def __init__(self, rows, summary=None, *, optional=True):
        self.rows = rows
        self.summary = summary if summary is not None else rows
        self.optional = optional
        self.calls = []

    def read(self, path, payload):
        self.calls.append((path, payload))
        if path.endswith("/columns/get"):
            return {"OrderId": {"name": "ID заказа", "groupingAllowed": True},
                    "DishDeleteTime": {"name": "Время удаления блюда", "groupingAllowed": self.optional},
                    "WaiterName": {"name": "Официант", "groupingAllowed": True},
                    "DeleteTime": {"name": "Время удаления заказа", "groupingAllowed": True}}
        assert path.endswith("/olap/get")
        assert payload["filters"][0]["from"] == DAY
        assert payload["filters"][0]["to"] == "2026-12-08"
        assert payload["filters"][1]["values"] == [ORG]
        if "OrderNum" in payload["groupByRowFields"]:
            fields = payload["groupByRowFields"] + payload["aggregateFields"]
            return {"data": [{k: r[k] for k in fields if k in r} for r in self.rows]}
        grouped = defaultdict(lambda: {k: Decimal(0) for k in SALES_SUM})
        for r in self.summary:
            key = tuple(r[k] for k in SALES_GROUP)
            for k in SALES_SUM:
                grouped[key][k] += Decimal(r[k])
        return {"data": [dict(zip(SALES_GROUP, key), **{k: int(v) for k, v in vals.items()})
                         for key, vals in grouped.items()]}


def test_only_with_writeoff_triggers_full_order_context():
    rows = [row("Tea", audit.WITH, card="", name=""), row("Water"), row("Coffee", audit.WITHOUT),
            row("Other", order="002", order_id="order-2"), row("Unrelated removed", audit.WITHOUT, order="003", order_id="order-3")]
    payload = audit.collect(Client(rows), ORG, NOW)
    assert len(payload["deletions"]) == 1
    assert {r["DishName"] for r in payload["orders"]} == {"Tea", "Water", "Coffee"}
    deleted = payload["deletions"][0]
    assert deleted["Delivery.CustomerCardNumber"] == "0000123456"
    assert deleted["Delivery.CustomerName"] == "=Example"
    assert "Карта из того же заказа" in deleted["_context"]
    assert payload["metadata"][0]["optional"]["deleted_at"] == "DishDeleteTime"
    assert "deleted_by" not in payload["metadata"][0]["optional"]
    data = audit.workbook(payload)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        sheets = z.read("xl/workbook.xml").decode()
        assert "Удаления со списанием" in sheets and "Полные заказы" in sheets
        values = z.read("xl/sharedStrings.xml").decode()
        assert "0000123456" in values and "=Example" in values
        assert "Unrelated removed" not in values
        assert "<f>" not in z.read("xl/worksheets/sheet1.xml").decode()


def test_source_disagreement_unknown_status_and_no_fake_deletion_time():
    removed = row("Tea", audit.WITH)
    with pytest.raises(ValueError, match="disagree"):
        audit.collect(Client([], summary=[removed]), ORG, NOW)
    with pytest.raises(ValueError, match="Unknown"):
        audit.collect(Client([row("Tea", "UNKNOWN")]), ORG, NOW)
    data = audit.collect(Client([removed], optional=False), ORG, NOW)
    assert "deleted_at" not in data["metadata"][0]["optional"]
    assert "DishServicePrintTime" in data["deletions"][0]
    assert audit.collect(Client([row("Tea", audit.WITHOUT)]), ORG, NOW)["deletions"] == []


def test_reused_check_number_and_ambiguous_identity():
    rows = [row("Tea", audit.WITH), row("Water", card="other"), row("Other", order_id="order-2")]
    data = audit.collect(Client(rows), ORG, NOW)
    assert len(data["orders"]) == 2
    assert "Разные значения карты" in data["deletions"][0]["_context"]


def test_delivery_once_only_owner_and_no_tournament_dependency(tmp_path, monkeypatch):
    monkeypatch.setenv("HJOPS_IIKO_ENABLED", "true")
    monkeypatch.setenv("HJOPS_FILES_ENABLED", "false")
    db_path = tmp_path / "iiko.sqlite"
    import sqlite3
    with sqlite3.connect(db_path) as db:
        prepare(db)
        data = audit.collect(Client([row("Tea", audit.WITH)]), ORG, NOW)
        slot = latest_slot(audit.JOB, NOW).astimezone(timezone.utc).isoformat()
        db.execute("INSERT INTO iiko_sync_runs VALUES(?,?,?,?,?,?,?,?,?)", (ORG, audit.JOB, slot, "ok", 1, slot, slot, json.dumps(data), None))
    store = Store(tmp_path / "ops.sqlite")
    settings = Settings(owner_user_id=101, operations_chat_ids=frozenset({-100}), sending_enabled=True)
    assert not audit.queue_daily(store, settings, db_path, ORG, NOW - timedelta(minutes=1))
    assert audit.queue_daily(store, settings, db_path, ORG, NOW)
    assert not audit.queue_daily(store, settings, db_path, ORG, NOW)
    queued = store.conn.execute("SELECT * FROM outgoing").fetchone()
    assert queued["target_chat_id"] == 101
    assert attachment(settings, store, queued)["name"] == "JACK_deletions_2026-12-07.xlsx"
    with pytest.raises(FileProblem):
        attachment(settings, store, dict(queued, target_chat_id=202))
    class API:
        def send_document(self, data, name, mime, chat_id, caption):
            assert chat_id == 101 and name.endswith(".xlsx") and data
            return {"message_id": 321}
    assert deliver_pending(API(), settings, store) == 1
    assert store.conn.execute("SELECT COUNT(*) FROM file_outbox").fetchone()[0] == 0


def test_missing_snapshot_is_not_zero_then_retries(tmp_path):
    store = Store(tmp_path / "ops.sqlite")
    settings = Settings(owner_user_id=101, operations_chat_ids=frozenset({-100}), sending_enabled=True)
    assert not audit.queue_daily(store, settings, tmp_path / "absent.sqlite", ORG, NOW + timedelta(minutes=15))
    assert not audit.queue_daily(store, settings, tmp_path / "absent.sqlite", ORG, NOW + timedelta(minutes=16))
    rows = store.conn.execute("SELECT target_chat_id,text FROM outgoing").fetchall()
    assert len(rows) == 1 and rows[0][0] == 101 and "Данные не подтверждены" in rows[0][1]
    assert "удалений со списанием нет" not in rows[0][1]


def test_cloud_column_metadata_respects_can_group_and_display_name():
    class Metadata:
        def read(self, path, payload):
            return {"columns": [
                {"name": "OrderId", "displayName": "ID заказа", "canGroup": True},
                {"name": "DishDeleteTime", "displayName": "Время удаления блюда", "canGroup": False},
                {"name": "DeleteReason", "displayName": "Причина удаления блюда", "canGroup": True},
                {"name": "DeleteTime", "displayName": "Время удаления заказа", "canGroup": True},
            ]}
    assert audit._optional_fields(Metadata()) == {"order_id": "OrderId", "reason": "DeleteReason"}
