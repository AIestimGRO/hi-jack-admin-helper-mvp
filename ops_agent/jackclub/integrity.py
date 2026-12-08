"""Independent, read-only accounting reconciliation before rating corrections.

Accounting-day totals are a cross-check, not evidence of individual player
identity. A mismatch is never repaired by guessing or adding deleted items.
"""
import os
import sqlite3
from collections import Counter
from datetime import timedelta
from decimal import Decimal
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
            if not qty.is_finite() or qty <= 0 or qty != qty.to_integral_value():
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


def source_integrity_issues(events, start, end):
    """Production gate; independent local OLAP snapshot, no network or writes."""
    if not enabled():
        return []
    from ..iiko_analytics import open_readonly, day_rows
    day = stamp(start).date()
    org = os.getenv("HJOPS_IIKO_ORGANIZATION", "")
    if not org or stamp(end).date() not in (day, day + timedelta(days=1)):
        return [Issue("integrity_unavailable", "OLAP", "Нет сопоставимого бухгалтерского дня или организации.")]
    try:
        with open_readonly(os.getenv("HJOPS_IIKO_DATABASE", "/var/lib/hi-jack-ops-iiko-test/inventory.sqlite")) as db:
            rows, covered = day_rows(db, org, "sales", day, day + timedelta(days=1))
        return compare_accounting(rows, covered, events, start, end)
    except (OSError, ValueError, KeyError, ArithmeticError, sqlite3.Error):
        return [Issue("integrity_unavailable", "OLAP", "Независимая бухгалтерская выгрузка недоступна. Повтори после синхронизации.")]
