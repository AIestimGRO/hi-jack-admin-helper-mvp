"""Deterministic local analytics. All dates use the iiko accounting day.

Rolling snapshots and historical windows overlap; choose one newest successful
source per completed day. No estimate is a fiscal or audited P&L statement.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from .iiko import MSK
from .iiko_history import history_start
from .iiko_discrepancies import audit_discrepancies, candidate_pairs
from .stock_policy import mode as stock_mode, counts as policy_counts, LABELS, catalog_config, controlled, observation_labels


def number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        n = Decimal(str(value))
        return n if n.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def ref_id(value):
    if isinstance(value, dict):
        value = value.get("id") or value.get("productId")
    return value if isinstance(value, str) and value else None


def fmt(value):
    return "н/д" if value is None else f"{value:,.2f}".replace(",", " ")


def open_readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)


def latest(conn, org, job):
    row = conn.execute("SELECT payload,requested_at,slot_at FROM iiko_sync_runs "
                       "WHERE organization_id=? AND job=? AND status='ok' "
                       "ORDER BY slot_at DESC LIMIT 1", (org, job)).fetchone()
    return (json.loads(row[0]), row[1], row[2]) if row else ({}, None, None)


def day_rows(conn, org, job, start, end, *, captures=None):
    """Return records and coverage for [start,end), excluding ambiguous end-day."""
    candidates = []
    for payload, captured in conn.execute(
        "SELECT payload,finished_at FROM iiko_sync_runs WHERE organization_id=? AND job=? AND status='ok'",
        (org, job)):
        candidates.append((json.loads(payload), captured))
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='iiko_history'").fetchone():
        for payload, captured in conn.execute(
            "SELECT payload,collected_at FROM iiko_history WHERE organization_id=? AND job=?",
            (org, job)):
            candidates.append((json.loads(payload), captured))
    prepared = []
    field = "OpenDate.Typed" if job == "sales" else "date"
    for payload, captured in candidates:
        window = payload["window"][0]
        lo, hi = date.fromisoformat(window["from"]), date.fromisoformat(window["to"])
        by_day = {}
        for row in payload[job]:
            value = row.get(field)
            if not isinstance(value, str):
                raise ValueError("Missing accounting date")
            d = date.fromisoformat(value[:10])
            by_day.setdefault(d, []).append(row)
        prepared.append((lo, hi, captured, by_day))
    records, covered = [], 0
    day = start
    while day < end:
        valid = [p for p in prepared if p[0] <= day < p[1]]
        if valid:
            chosen = max(valid, key=lambda p: p[2])
            records.extend((chosen[2], row) for row in chosen[3].get(day, []))
            if captures is not None:
                captures.append(chosen[2])
            covered += 1
        day += timedelta(days=1)
    if job != "sales":
        dedup = {}
        for captured, row in records:
            key = row["documentId"]
            if key not in dedup or captured >= dedup[key][0]:
                dedup[key] = (captured, row)
        records = list(dedup.values())
    return [r for _, r in records], covered


def sales_metrics(rows):
    # Report the raw OLAP measure totals explicitly; refund/deletion semantics
    # must be reconciled with the club's standard iiko report before net P&L.
    keys = ("DishDiscountSumInt", "DishReturnSum", "ProductCostBase.ProductCost")
    totals = {}
    for key in keys:
        values = [number(row.get(key)) for row in rows]
        totals[key] = sum(values, Decimal(0)) if all(v is not None for v in values) else None
    return totals


def purchase_prices(invoices):
    """Compare only posted, nondeleted lines with explicit product/unit IDs."""
    result = {}
    for doc in invoices:
        if doc.get("deleted") is not False or doc.get("processed") is not True:
            continue
        supplier = ref_id(doc.get("counteragent"))
        if not supplier:
            continue
        for line in doc.get("items", []):
            product = ref_id(line.get("productId") or line.get("product"))
            unit = ref_id(line.get("amountUnitId") or line.get("amountUnit"))
            price = number(line.get("price"))
            amount = number(line.get("amount"))
            if not product or not unit or price is None or amount is None or amount <= 0 or price < 0:
                continue
            if line.get("isAdditionalExpense") is True:
                continue
            key = (product, unit, str(line.get("containerId") or ""), supplier)
            result.setdefault(key, []).append((str(doc.get("date", "")), price, amount))
    for values in result.values():
        values.sort()
    return result


def minimum_for_store(product, store):
    explicit = product.get("minimumStoreBalanceLevels")
    if explicit is not None and not isinstance(explicit, list):
        return None
    matches = [r for r in (explicit or []) if isinstance(r, dict) and r.get("storeId") == store]
    if len(matches) > 1:
        return None
    if matches:
        flag = matches[0].get("valueAssigned")
        if flag is True:
            return number(matches[0].get("value"))
        if flag is not False:
            return None
    return number(product.get("defaultMinimumStoreBalanceLevel"))


def stock_issues(catalog, stock, *, include_low=False, audit_config=None):
    audit_config=catalog_config(catalog.get('products',[]),audit_config)
    products = {p["productId"]: p for p in catalog.get("products", []) if not p.get("isDeleted")}
    stores = {s["id"]: s for s in catalog.get("stores", []) if not s.get("deleted")}
    issues = []
    labels=observation_labels(catalog.get("products",[]),audit_config)
    for row in stock.get("stock", []):
        pid, sid = row.get("productId"), row.get("storeId")
        p, s = products.get(pid), stores.get(sid)
        qty = number(row.get("quantity"))
        if not s or qty is None or not controlled(p,audit_config):
            continue
        # Do not silently normalize BSH or infer sellable quantities.
        if qty < 0:
            note="; "+labels[sid,pid] if (sid,pid) in labels else ""
            issues.append((sid, pid, f"{s.get('name')}: {p.get('name')} — {qty}"+note))
        elif include_low and p.get("type") == "GOODS":
            minimum = minimum_for_store(p, sid)
            if minimum is not None and minimum > 0 and qty < minimum:
                issues.append((sid, pid, f"{s.get('name')}: {p.get('name')} — {qty}, минимум {minimum} (сверить)"))
    return issues


def load_audit_config(path):
    if not path or not Path(path).exists():
        return {}
    with Path(path).open(encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, dict):
        raise ValueError("Invalid local audit configuration")
    return data


def discrepancy_text(catalog, stock, org, config):
    products = catalog.get("products", [])
    stores = catalog.get("stores", [])
    names = {p["productId"]: p.get("name", "") for p in products}
    config=catalog_config(products,config)
    controlled_ids = {p["productId"] for p in products if controlled(p,config)}
    aliases = config.get("approved_pairs", {})
    standalone = config.get("standalone_ids", [])
    if not isinstance(aliases, dict) or not isinstance(standalone, list):
        raise ValueError("Invalid local alias configuration")
    candidates = candidate_pairs(products, standalone_ids=standalone)
    rows = audit_discrepancies(products, stores, stock.get("stock", []),
                               aliases, org, standalone_ids=standalone)
    lines = []
    for row in rows:
        if "main_id" in row:
            if row["main_id"] not in controlled_ids or any(
                p["product_id"] not in controlled_ids for p in row["parallel_balances"]
            ):
                continue
        elif row["parallel_id"] not in controlled_ids:
            continue
        if len(lines) >= 20:
            break
        if "main_id" in row:
            lines.append(f"{names.get(row['main_id'],row['main_id'])}: iiko {row['main_quantity']}; "
                         f"расхождение {row['negative_discrepancy']}; "
                         f"гипотеза для физической сверки {row['unverified_physical_estimate'] or 'н/д'}")
        elif row["status"] != "standalone_accounting_position":
            lines.append(f"{names.get(row['parallel_id'],row['parallel_id'])}: "
                         f"{row['parallel_quantity']}; требуется сверка")
    review = [p for p in candidates if p["status"] == "review_required"
              and p["parallel_id"] not in aliases
              and p["parallel_id"] in controlled_ids
              and all(mid in controlled_ids for mid in p["candidate_ids"])]
    if review:
        lines.append("Связи на проверку: " + ", ".join(names.get(p["parallel_id"], "") for p in review))
    return "\n".join(lines)


def report(conn, org, today, kind="daily", audit_config=None, query="", *, now=None):
    catalog, cat_at, _ = latest(conn, org, "catalog")
    stock, stock_at, _ = latest(conn, org, "stock")
    include_discrepancies=audit_config is not None
    audit_config=catalog_config(catalog.get("products",[]),audit_config)
    if kind in {"stock","stock_raw"}:
        products = {p["productId"]: p for p in catalog.get("products", []) if not p.get("isDeleted")}
        stores = {s["id"]: s.get("name", "") for s in catalog.get("stores", []) if not s.get("deleted")}
        if kind == "stock_raw":
            if not query:
                return "Укажи название: /iiko_stock_raw молоко. Это учётные данные, не складской контроль."
            selected = []
            for r in stock.get("stock", []):
                p=products.get(r.get("productId"))
                if p and r.get("storeId") in stores and query.casefold() in p.get("name","").casefold():
                    selected.append(f"{stores[r['storeId']]}: {p.get('name')} — {r.get('quantity')} [{LABELS[stock_mode(p,audit_config)]}]")
            return "Исходные остатки iiko на " + str(stock_at or "н/д") + "\n" + ("\n".join(selected[:30]) or "Нет совпадений; отсутствие строки не означает нулевой остаток.")
        from .supply_stock import consolidated_stock, render_stock, negative_control, operational_issues
        now=now or datetime.now(MSK)
        groups=consolidated_stock(catalog,stock,org,audit_config,stock_at=stock_at,now=now)
        issues,uncertain=negative_control(catalog,stock,org,audit_config,stock_at=stock_at,now=now)
        low=operational_issues(catalog,stock,org,audit_config,stock_at=stock_at,now=now)
        if query:
            return "Консолидированные остатки iiko на " + str(stock_at or "н/д") + "\n" + render_stock(groups,query) + "\nРасчётный ориентир, не подтверждённое физическое наличие."
        counts = policy_counts(products.values(),audit_config)
        from .supply_stock import stock_snapshot_fresh
        fresh=bool(cat_at) and stock_snapshot_fresh(stock_at,now)
        below_minimum=[]
        for group in groups:
            qty=group["estimated_quantity"]
            product=products[group["product_id"]]
            minimum=minimum_for_store(product,group["store_id"]) if product.get("type")=="GOODS" else None
            if (not group["reasons"] and qty is not None and minimum is not None
                    and 0 <= qty < minimum):
                below_minimum.append(group)
        return ("Склад (учётные данные iiko): " + str(stock_at or "нет данных") +
                "\nОтрицательные суммарные остатки: " + (str(len(issues)) if fresh else "н/д (снимок не подтверждён)") +
                "\nОтдельная сверка отрицательных строк: " + (str(len(uncertain)) if stock_at and cat_at else "н/д") +
                "\nНиже настроенного минимума (подтверждённые расчётные остатки, только сверка): " + (str(len(below_minimum)) if fresh else "н/д") +
                "\nВсего групп для операционной проверки: " + (str(len(low)) if stock_at and cat_at else "н/д") +
                f"\nВ каталоге: стандартный контроль {counts['standard']}; упрощённый {counts['simplified']}; исключённый {counts['excluded']}." +
                "\n" + "\n".join(x[2] for x in low[:25]) +
                ("\nКонсолидированные остатки подтверждённых дублей:\n" + render_stock([r for r in groups if len(r["members"])>1]) if any(len(r["members"])>1 for r in groups) else "") +
                "\nТребуется физическая сверка; это не доступный к продаже остаток." +
                ("\n" + discrepancy_text(catalog, stock, org, audit_config) if include_discrepancies else ""))
    if kind == "prices":
        start = history_start(today)
        docs, covered = day_rows(conn, org, "invoices", start, today)
        prices = purchase_prices(docs)
        products = {p["productId"]: p.get("name", "") for p in catalog.get("products", [])}
        directory, _, _ = latest(conn, org, "directory")
        suppliers = {p["id"]: p.get("name", "") for p in directory.get("suppliers", [])}
        lines = [f"История закупок: {covered}/{(today-start).days} дней; сравнимых групп: {len(prices)}"]
        matching = [(key, values) for key, values in prices.items()
                    if not query or query.casefold() in products.get(key[0],key[0]).casefold()]
        for (pid, unit, container, supplier), values in sorted(matching, key=lambda x: x[1][-1][0], reverse=True)[:20]:
            lines.append(f"{products.get(pid,pid)} / {suppliers.get(supplier,supplier)}: "
                         f"посл. {fmt(values[-1][1])}; мин–макс {fmt(min(v[1] for v in values))}–{fmt(max(v[1] for v in values))}; "
                         f"строк {len(values)}")
        return "\n".join(lines)
    yesterday = today - timedelta(days=1)
    sales, covered = day_rows(conn, org, "sales", yesterday, today)
    invoices, ic = day_rows(conn, org, "invoices", yesterday, today)
    writeoffs, wc = day_rows(conn, org, "writeoffs", yesterday, today)
    totals = sales_metrics(sales) if covered else {}
    finance, finance_at, _ = latest(conn, org, "finance")
    from .supply_stock import negative_control_summary
    lines = [f"JACK • iiko • {yesterday:%d.%m.%Y}",
             "Сумма продаж OLAP: " + fmt(totals.get("DishDiscountSumInt")),
             "Возвраты OLAP: " + fmt(totals.get("DishReturnSum")),
             "Себестоимость OLAP: " + fmt(totals.get("ProductCostBase.ProductCost")),
             "Приходные документы: " + (str(len(invoices)) if ic else "н/д"),
             "Документы списаний: " + (str(len(writeoffs)) if wc else "н/д"),
             "Остатки получены: " + str(stock_at or "н/д"),
             negative_control_summary(catalog,stock,org,audit_config,stock_at=stock_at,now=datetime.now(MSK)) if stock_at and cat_at else "Отрицательные суммарные остатки: н/д",
             ("Финансовые проводки: " + str(len(finance["finance"])) + " счетов; выгрузка " + str(finance_at)
              if finance_at else "Финансовые проводки: нет подтверждённых данных (не ноль)."),
             "Чистая прибыль не рассчитана: нужна сверка возвратов, проводок и расходов."]
    for job in ("sales", "invoices", "writeoffs", "finance"):
        run = conn.execute("SELECT status,requested_at FROM iiko_sync_runs WHERE organization_id=? AND job=? ORDER BY slot_at DESC LIMIT 1", (org,job)).fetchone()
        if not run:
            lines.append(f"{job}: нет синхронизации")
        elif run[0] != "ok":
            lines.append(f"{job}: последняя попытка неуспешна; использована история, если доступна")
        else:
            lines.append(f"{job}: обновлено {run[1]}")
    if kind == "finance":
        directory, directory_at, _ = latest(conn, org, "directory")
        lines.append("Справочник счетов: " + (str(len(directory.get("accounts", []))) if directory_at else "н/д"))
        if not finance_at:
            lines.append("Доступна базовая аналитика OLAP; получение проводок требует отдельной проверки API.")
        for account in finance.get("finance", [])[:35]:
            lines.append(f"{account.get('name')}: изменение за период {fmt(number(account.get('periodChangeAmount')))}")
        lines.append("Изменения разных счетов не суммируются (двойная запись).")
    return "\n".join(lines)


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", required=True)
    parser.add_argument("--organization", required=True)
    parser.add_argument("--audit-config")
    parser.add_argument("--query", default="")
    parser.add_argument("--kind", choices=("daily", "stock", "stock_raw", "prices", "finance"), default="daily")
    args = parser.parse_args()
    with open_readonly(args.database) as conn:
        print(report(conn, args.organization, datetime.now(MSK).date(), args.kind, load_audit_config(args.audit_config), args.query))


if __name__ == "__main__":
    main()
