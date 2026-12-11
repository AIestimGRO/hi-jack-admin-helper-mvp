import json
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal

import pytest

from ops_agent.iiko_analytics import day_rows, purchase_prices, report
from ops_agent.iiko_history import history_start, windows, prepare_history
from ops_agent.iiko_scheduler import prepare, latest_slot, enabled_jobs, run_due, CORE_JOBS
from ops_agent.iiko_finance import collect_finance
from ops_agent.iiko_storage import InventoryStore
from ops_agent.core import Settings, Store, OperationsAgent
from ops_agent.bot import deliver_pending

ORG = "test-org"
TODAY = date(2026, 12, 2)
NOW = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)


def insert_run(conn, job, data, at=NOW):
    stamp = at.isoformat()
    with conn:
        conn.execute("INSERT INTO iiko_sync_runs VALUES(?,?,?,?,?,?,?,?,?)",
                     (ORG, job, stamp, "ok", 1, stamp, stamp, json.dumps(data), None))


@pytest.fixture
def inventory(tmp_path):
    store = InventoryStore(tmp_path / "iiko" / "inventory.sqlite")
    prepare(store.conn)
    yield store
    store.close()


def test_history_calendar_windows():
    assert history_start(date(2026, 8, 31)) == date(2026, 2, 28)
    spans = list(windows(TODAY))
    assert spans[0][0] == date(2026, 6, 2)
    assert spans[-1][1] == TODAY
    assert all(a[1] == b[0] for a, b in zip(spans, spans[1:]))
    assert all((b-a).days <= 7 for a,b in spans)


def test_overlapping_windows_latest_source_and_coverage(inventory):
    conn = inventory.conn
    prepare_history(conn)
    def payload(amount):
        return {"window": [{"from": "2026-11-25", "to": "2026-12-02"}],
                "sales": [{"OpenDate.Typed": "2026-12-01", "DishDiscountSumInt": amount}]}
    with conn:
        conn.execute("INSERT INTO iiko_history VALUES(?,?,?,?,?,?)",
                     (ORG, "sales", "2026-11-25", "2026-12-02",
                      (NOW-timedelta(days=1)).isoformat(), json.dumps(payload(10))))
    insert_run(conn, "sales", payload(20))
    rows, covered = day_rows(conn, ORG, "sales", TODAY-timedelta(days=1), TODAY)
    assert covered == 1 and len(rows) == 1 and rows[0]["DishDiscountSumInt"] == 20
    assert day_rows(conn, ORG, "sales", TODAY, TODAY+timedelta(days=1)) == ([], 0)


def test_prices_separate_units_and_exclude_unposted():
    base = {"documentId": "d", "date": "2026-12-01", "processed": True,
            "deleted": False, "counteragent": {"id": "s"},
            "items": [{"product": {"id": "p"}, "amountUnit": {"id": "u"},
                       "price": 25, "amount": 2}]}
    prices = purchase_prices([base, dict(base, processed=False)])
    assert list(prices.values())[0] == [("2026-12-01", Decimal(25), Decimal(2))]
    assert len(prices) == 1


def test_finance_requests_account_id_and_keeps_side_separate():
    class Client:
        def read(self, path, payload):
            assert payload["accountId"] == "a"
            assert payload["organizationIds"] == [ORG]
            return {"accountId": "a", "periodChangeAmount": 20,
                    "postings": [{"postingId": "x", "postingAmount": 20, "comment": "private"}]}
    data = collect_finance(Client(), ORG, NOW, [{"id": "a", "name": "Cash"}])
    assert data["finance"][0]["periodChangeAmount"] == 20
    assert "comment" not in data["finance"][0]["postings"][0]


def test_weekly_directory_slot():
    assert latest_slot("directory", NOW).date() == date(2026, 11, 30)
    assert latest_slot("directory", datetime(2026, 11, 30, 0, 0, tzinfo=timezone.utc)).hour == 3


def seed_inventory(inventory):
    insert_run(inventory.conn, "catalog", {
        "products": [{"productId": "p", "name": "Water", "type": "GOODS", "amountUnitId": "unit",
                      "defaultMinimumStoreBalanceLevel": 5}],
        "stores": [{"id": "s", "name": "Bar"}]})
    insert_run(inventory.conn, "stock", {"stock": [
        {"organizationId": ORG, "storeId": "s", "productId": "p", "quantity": 2}]})


def test_low_stock_is_review_not_order(inventory):
    seed_inventory(inventory)
    assert "Water" in report(inventory.conn, ORG, TODAY, "stock", query="water")
    text=report(inventory.conn, ORG, TODAY, "stock", now=NOW)
    assert "Ниже настроенного минимума (подтверждённые расчётные остатки, только сверка): 1" in text
    assert "Water — 2" in text and "минимум основной позиции 5" in text
    stale=report(inventory.conn, ORG, TODAY, "stock", now=NOW+timedelta(hours=15))
    assert "Отрицательные суммарные остатки: н/д" in stale
    assert "Ниже настроенного минимума (подтверждённые расчётные остатки, только сверка): н/д" in stale


def test_report_and_task_once_with_explicit_leadership_target(inventory, tmp_path, monkeypatch):
    seed_inventory(inventory)
    monkeypatch.setenv("HJOPS_IIKO_ENABLED", "true")
    monkeypatch.setenv("HJOPS_IIKO_ORGANIZATION", ORG)
    monkeypatch.setenv("HJOPS_IIKO_DATABASE", str(tmp_path / "iiko" / "inventory.sqlite"))
    monkeypatch.setenv("HJOPS_IIKO_REPORT_CHAT_ID", "-200")
    monkeypatch.setenv("HJOPS_IIKO_AUDIT_CONFIG", str(tmp_path / "absent.json"))
    settings = Settings(owner_user_id=101, operations_chat_ids=frozenset({-100}),
                        strategy_chat_ids=frozenset({-200}), sending_enabled=True,
                        management_enabled=True)
    ops = Store(tmp_path / "ops.sqlite")
    agent = OperationsAgent(settings, ops)
    agent.iiko.tick(agent.manager, NOW)
    agent.iiko.tick(agent.manager, NOW)
    rows = ops.conn.execute("SELECT status,source_type FROM work_items").fetchall()
    assert len(rows) == 1 and tuple(rows[0]) == ("pending", "iiko")
    queued = ops.conn.execute("SELECT target_chat_id,event_key FROM outgoing").fetchall()
    assert sum(r[0] == -200 for r in queued) == 1
    assert all(r[0] in (-200, 101) for r in queued)
    class API:
        def call(self, method, payload):
            assert payload["chat_id"] in (-200, 101)
            return {"message_id": 1}
    deliver_pending(API(), settings, ops)
    assert not ops.pending_outgoing()
    ops.conn.close()


def test_report_target_cannot_be_staff(tmp_path, monkeypatch):
    monkeypatch.setenv("HJOPS_IIKO_ENABLED", "true")
    monkeypatch.setenv("HJOPS_IIKO_ORGANIZATION", ORG)
    monkeypatch.setenv("HJOPS_IIKO_REPORT_CHAT_ID", "-100")
    settings = Settings(owner_user_id=101, operations_chat_ids=frozenset({-100}))
    ops = Store(tmp_path / "ops.sqlite")
    with pytest.raises(ValueError):
        OperationsAgent(settings, ops)
    ops.conn.close()


def test_financial_postings_explicit_opt_in():
    assert "finance" not in enabled_jobs()
    assert "finance" in enabled_jobs(True)
    assert set(CORE_JOBS) == {"catalog", "stock", "sales", "invoices", "writeoffs", "directory"}


def test_default_sync_never_calls_experimental_finance(inventory, monkeypatch):
    from ops_agent import iiko_scheduler as scheduler
    calls = []
    def collect(client, org, job, at):
        calls.append(job)
        return {job: []}
    def directory(client):
        calls.append("directory")
        return {"accounts": [], "suppliers": []}
    def finance(*args):
        pytest.fail("Experimental finance called without opt-in")
    monkeypatch.setattr(scheduler, "collect", collect)
    monkeypatch.setattr(scheduler, "collect_directory", directory)
    monkeypatch.setattr(scheduler, "collect_finance", finance)
    result = run_due(inventory, object(), ORG, clock=lambda: NOW)
    assert set(calls) == set(CORE_JOBS)
    assert all(v.startswith("ok:") for v in result.values())


def test_missing_finance_report_does_not_claim_zero(inventory):
    text = report(inventory.conn, ORG, TODAY, "finance")
    assert "нет подтверждённых данных (не ноль)" in text
    assert "Чистая прибыль не рассчитана" in text
