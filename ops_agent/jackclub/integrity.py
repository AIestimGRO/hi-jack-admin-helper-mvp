"""Independent, read-only accounting reconciliation before rating corrections.

Accounting-day totals are a cross-check, not evidence of individual player
identity. A mismatch is never repaired by guessing or adding deleted items.
"""
import os
import sqlite3
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from .engine import Issue, classify, norm, stamp

_DELETED = {"DELETED_WITHOUT_WRITEOFF", "DELETED_WITH_WRITEOFF", "DELETED"}


def accounting_positions(rows):
    """Separate active, explicitly deleted and ambiguous gaming rows."""
    active, excluded, uncertain = [], [], []
    for row in rows:
        name = row.get("DishName", "")
        if not classify(name)[0]:
            continue
        try:
            qty = Decimal(str(row["DishAmountInt"]))
        except (KeyError, ArithmeticError, ValueError):
            uncertain.append(row)
            continue
        if not qty.is_finite() or qty < 0:
            uncertain.append(row)
            continue
        dish_status = row.get("DeletedWithWriteoff")
        order_status = row.get("OrderDeleted")
        storned = row.get("Storned")
        if dish_status in _DELETED or order_status == "DELETED":
            excluded.append(row)
        elif dish_status == order_status == "NOT_DELETED" and (storned in ("FALSE", False) or (storned in ("TRUE", True) and qty == 0)):
            active.append(row)
        else:
            uncertain.append(row)
    return active, excluded, uncertain


def accounting_counts(rows):
    counts = Counter()
    for row in rows:
        counts[norm(row["DishName"])] += Decimal(str(row["DishAmountInt"]))
    return counts


def window_counts(events, start, end):
    counts = Counter()
    start, end = stamp(start), stamp(end)
    for event in events:
        if start <= stamp(event.time) < end and classify(event.dish)[0]:
            qty = Decimal(str(event.quantity))
            if not qty.is_finite() or qty < 0 or qty != qty.to_integral_value():
                raise ValueError("invalid gaming quantity")
            counts[norm(event.dish)] += qty
    return counts


def compare_accounting(rows, coverage, events, start, end):
    """Compare raw uncorrected positions by exact normalized position name."""
    if coverage != 1:
        return [Issue("integrity_unavailable", "OLAP", "Нет независимой бухгалтерской выгрузки за игровой день. Повтори после синхронизации.")]
    active, _, uncertain = accounting_positions(rows)
    if uncertain:
        return [Issue("integrity_status_unknown", "OLAP", f"Неоднозначный статус или количество игровых позиций: {len(uncertain)} строк. Нужна проверка iiko.")]
    try:
        expected = accounting_counts(active)
        actual = window_counts(events, start, end)
    except (ValueError, ArithmeticError):
        return [Issue("integrity_invalid_quantity", "OLAP", "Некорректное количество игровых позиций. Нужна проверка iiko.")]
    differences = [f"{k}: OLAP {expected[k]}, рейтинг {actual[k]}" for k in sorted(expected.keys() | actual.keys()) if expected[k] != actual[k]]
    if differences:
        return [Issue("integrity_mismatch", "OLAP", "Независимая сверка не совпала: " + "; ".join(differences) + ". Проверить игровое окно, статусы и счета; не добавлять позиции автоматически.")]
    return []


def enabled():
    return os.getenv("HJOPS_IIKO_ENABLED", "").lower() == "true" or os.getenv("HJOPS_JACKCLUB_RATING_WRITE_ENABLED") == "true"


DEFAULT_DATABASE = "/var/lib/hi-jack-ops-iiko-test/inventory.sqlite"


def publish_source_binding(conn, iiko_enabled, org, path):
    """The authenticated main poller publishes its explicit read-only source
    binding to the shared private OPS database. No API credentials are copied.
    A disabled integration overwrites the previous binding, rather than leaving
    a stale organization behind. Workers never infer an organization from sales.
    """
    if iiko_enabled and (not org or not Path(path).is_absolute()):
        raise ValueError("Invalid iiko source binding")
    with conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS jc_iiko_source_binding (
            id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL,
            organization_id TEXT NOT NULL, database_path TEXT NOT NULL)""")
        conn.execute("""INSERT INTO jc_iiko_source_binding VALUES (1,?,?,?)
            ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled,
            organization_id=excluded.organization_id,database_path=excluded.database_path""",
                     (int(bool(iiko_enabled)), org if iiko_enabled else "",
                      str(Path(path)) if iiko_enabled else ""))


def _source_binding(conn):
    if conn is None:
        return None
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jc_iiko_source_binding'").fetchone():
        return None
    return conn.execute("SELECT enabled,organization_id,database_path FROM jc_iiko_source_binding WHERE id=1").fetchone()


def source_integrity_issues(events, start, end, *, ops_db=None):
    """Production gate; independent local OLAP snapshot, no network or writes.
    Rating workers inherit the authenticated poller's explicit source binding
    via the same OPS database when their own environment omits iiko settings.
    Conflicting settings are errors, never a reason to guess or skip a check.
    """
    from ..iiko_analytics import open_readonly, day_rows
    day = stamp(start).date()
    org = os.getenv("HJOPS_IIKO_ORGANIZATION", "")
    explicit_path = os.getenv("HJOPS_IIKO_DATABASE", "")
    try:
        binding = _source_binding(ops_db)
        if binding is not None and binding[0]:
            bound_org, bound_path = binding[1], binding[2]
            if ((org and org != bound_org)
                    or (explicit_path and Path(explicit_path).resolve() != Path(bound_path).resolve())):
                return [Issue("integrity_configuration_mismatch", "OLAP", "Конфигурации iiko основного агента и процесса рейтинга различаются. Нужна проверка настроек.")]
            org = bound_org
            path = bound_path
        elif binding is not None and not binding[0]:
            if not enabled():
                return []
            return [Issue("integrity_unavailable", "OLAP", "Основной агент сообщил, что интеграция iiko отключена.")]
        elif not enabled():
            return []
        else:
            path = explicit_path or DEFAULT_DATABASE
        if not org or not path or not Path(path).is_absolute():
            return [Issue("integrity_unavailable", "OLAP", "Не передана конфигурация организации или локальной базы iiko процессу рейтинга.")]
        if stamp(end).date() not in (day, day + timedelta(days=1)):
            return [Issue("integrity_unavailable", "OLAP", "Расчётное окно не соответствует одному бухгалтерскому дню iiko.")]
        with open_readonly(path) as db:
            rows, covered = day_rows(db, org, "sales", day, day + timedelta(days=1))
        return compare_accounting(rows, covered, events, start, end)
    except (OSError, ValueError, KeyError, ArithmeticError, sqlite3.Error):
        return [Issue("integrity_unavailable", "OLAP", "Независимая бухгалтерская выгрузка недоступна. Повтори после синхронизации.")]
