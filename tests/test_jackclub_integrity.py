"""Regression cases for raw OLAP versus rating source, no live data."""
from datetime import datetime, timedelta
from decimal import Decimal as D
from ops_agent.jackclub.engine import Event, MSK
from ops_agent.jackclub.integrity import accounting_positions, accounting_counts, compare_accounting

START = datetime(2026, 12, 7, 16, tzinfo=MSK)
END = START + timedelta(hours=12)


def row(name, qty, status="NOT_DELETED", order="NOT_DELETED", storned="FALSE"):
    return {"DishName": name, "DishAmountInt": qty, "DeletedWithWriteoff": status, "OrderDeleted": order, "Storned": storned}


def event(name, qty, when=START):
    return Event("order", name, when, D(qty))


def test_incident_129_deleted_entries_not_missing():
    active = [row("ФриЭнтри", 23), row("РеЭнтри", 37), row("ФриРеЭнтри", 11), row("Адон", 12), row("ФриАдон", 4), row("Финишгейм", 23), row("БаунтиГрин 1", 50), row("БаунтиБлю 1", 11), row("БаунтиРед 1", 9), row("БаунтиГолд 1", 21)]
    removed = [row(n, q, "DELETED_WITHOUT_WRITEOFF") for n, q in [("Энтри", 4), ("Адон", 1), ("Финишгейм", 2), ("БаунтиГрин 1", 5), ("БаунтиБлю 1", 1), ("БаунтиГолд 1", 1)]]
    good, deleted, unknown = accounting_positions(active + removed)
    assert sum(accounting_counts(good).values()) == 201
    assert sum(accounting_counts(deleted).values()) == 14
    assert not unknown
    events = [event(r["DishName"], r["DishAmountInt"]) for r in active]
    assert not compare_accounting(active + removed, 1, events, START, END)
    assert compare_accounting(active + removed, 1, events[:-1], START, END)[0].code == "integrity_mismatch"


def test_same_total_wrong_type_and_half_bounty():
    rows = [row("Энтри", 1), row("БаунтиГрин 0.5", 2)]
    events = [event("ФриЭнтри", 1), event("БаунтиГрин 1", 2)]
    assert compare_accounting(rows, 1, events, START, END)[0].blocking
    assert not compare_accounting(rows, 1, [event("Энтри", 1), event("БаунтиГрин 0,5", 2)], START, END)


def test_late_old_and_future_events_not_current():
    rows = [row("Энтри", 1)]
    events = [event("Энтри", 1), event("Энтри", 2, START-timedelta(seconds=1)), event("РеЭнтри", 5, END)]
    assert not compare_accounting(rows, 1, events, START, END)


def test_deleted_order_and_storno_and_unknown():
    rows = [row("Энтри", 1, order="DELETED"), row("Энтри", 2, "DELETED_WITH_WRITEOFF"), row("Энтри", 0, storned="TRUE")]
    assert not compare_accounting(rows, 1, [event("Энтри", 0)], START, END)
    assert compare_accounting([row("Энтри", 1, storned="TRUE")], 1, [], START, END)[0].code == "integrity_status_unknown"
    assert compare_accounting([row("Энтри", 1, status=None)], 1, [], START, END)[0].blocking
    assert compare_accounting([], 0, [], START, END)[0].code == "integrity_unavailable"


def test_raw_snapshot_precedes_owner_correction():
    rows = [row("Энтри", 2), row("Финишгейм", 2)]
    raw = [event("Энтри", 2), event("Финишгейм", 2)]
    corrected = [event("Энтри", 1), event("Финишгейм", 1)]
    assert not compare_accounting(rows, 1, raw, START, END)
    assert compare_accounting(rows, 1, corrected, START, END)[0].blocking


def test_daily_report_excludes_deleted_without_changing_revenue(monkeypatch):
    from ops_agent import report_profiles
    active = dict(row("ФриЭнтри", 23), DishDiscountSumInt=0, DishReturnSum=0, **{"ProductCostBase.ProductCost": 0})
    deleted = dict(row("Энтри", 4, "DELETED_WITHOUT_WRITEOFF"), DishDiscountSumInt=4000, DishReturnSum=0, **{"ProductCostBase.ProductCost": 0})
    monkeypatch.setattr(report_profiles, "day_rows", lambda *args: ([active, deleted], 1))
    rendered = report_profiles.render(None, "club", END.date(), ["revenue", "gaming"])
    assert "Игровые позиции OLAP: 23.00 ед." in rendered
    assert "Удалённые игровые позиции (не входят в рейтинг): 4.00 ед." in rendered
    assert "  Энтри:" not in rendered
    assert "  ФриЭнтри: 23.00" in rendered
    assert "Выручка (OLAP): 4 000.00" in rendered


def test_daily_report_unknown_status_is_not_presented_as_zero(monkeypatch):
    from ops_agent import report_profiles
    monkeypatch.setattr(report_profiles, "day_rows", lambda *args: ([row("Энтри", 4, status=None)], 1))
    rendered = report_profiles.render(None, "club", END.date(), ["gaming"])
    assert "н/д (нет надёжной сверки статусов)" in rendered


def test_separate_rating_worker_uses_explicit_main_source_binding(monkeypatch, tmp_path):
    import sqlite3
    from contextlib import contextmanager
    from ops_agent.jackclub.integrity import publish_source_binding, source_integrity_issues
    from ops_agent import iiko_analytics

    db = sqlite3.connect(":memory:")
    source_path = tmp_path / "iiko.sqlite"
    # Main poller has iiko configured; worker has rating write enabled
    # but none of the iiko environment settings.
    publish_source_binding(db, True, "club", source_path)
    for key in ("HJOPS_IIKO_ENABLED", "HJOPS_IIKO_ORGANIZATION", "HJOPS_IIKO_DATABASE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HJOPS_JACKCLUB_RATING_WRITE_ENABLED", "true")

    @contextmanager
    def open_source(path):
        assert str(path) == str(source_path)
        yield "read-only-source"

    def read_rows(conn, org, job, start, end):
        assert (conn, org, job, start, end) == ("read-only-source", "club", "sales", START.date(), END.date())
        return [row("Энтри", 1)], 1

    monkeypatch.setattr(iiko_analytics, "open_readonly", open_source)
    monkeypatch.setattr(iiko_analytics, "day_rows", read_rows)
    assert source_integrity_issues([event("Энтри", 1)], START, END, ops_db=db) == []
    assert source_integrity_issues([], START, END, ops_db=db)[0].code == "integrity_mismatch"
    assert source_integrity_issues([event("Энтри", 1)], START, END)[0].code == "integrity_unavailable"
    monkeypatch.setenv("HJOPS_IIKO_ORGANIZATION", "other-club")
    assert source_integrity_issues([], START, END, ops_db=db)[0].code == "integrity_configuration_mismatch"
    monkeypatch.delenv("HJOPS_IIKO_ORGANIZATION")
    monkeypatch.setenv("HJOPS_IIKO_DATABASE", str(tmp_path / "wrong.sqlite"))
    assert source_integrity_issues([], START, END, ops_db=db)[0].code == "integrity_configuration_mismatch"
    monkeypatch.delenv("HJOPS_IIKO_DATABASE")
    assert source_integrity_issues([], START, END + timedelta(days=1), ops_db=db)[0].code == "integrity_unavailable"
    # A disabled main integration must not silently reuse the previous source.
    publish_source_binding(db, False, "club", source_path)
    assert source_integrity_issues([], START, END, ops_db=db)[0].code == "integrity_unavailable"
    db.close()
