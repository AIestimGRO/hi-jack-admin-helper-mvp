"""Deterministic, owner-reviewable procurement draft formatting.

Consumes only the bounded JACK CONTROL forecast. It never submits an order,
changes iiko, reserves stock, or makes a payment.
"""
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation

CENT = Decimal("0.01")


def _text(value, label, limit=180, *, allow_empty=False):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"invalid {label}")
    value = value.strip()
    if not value and not allow_empty:
        raise ValueError(f"missing {label}")
    if any(ord(c) < 32 and c not in "\n\t" for c in value):
        raise ValueError(f"invalid {label}")
    return value


def _decimal(value, label, *, allow_negative=False):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"invalid {label}")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"invalid {label}") from None
    if not result.is_finite() or (not allow_negative and result < 0):
        raise ValueError(f"invalid {label}")
    return result


def _money(value):
    amount = _decimal(value, "money")
    return amount.quantize(CENT) if amount is not None else None


def _fmt_money(value):
    return "н/д" if value is None else format(value.quantize(CENT), "f").replace(".", ",")


def _fmt_number(value):
    amount = _decimal(value, "number", allow_negative=True)
    if amount is None:
        return "н/д"
    rendered = format(amount.normalize(), "f")
    return rendered.replace(".", ",")


def _reasons(value):
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
        raise ValueError("invalid reasons")
    return list(dict.fromkeys(_text(x, "reason", 240) for x in value if x.strip()))


def build_document_plan(data, query=""):
    """Build XLSX tables from exact forecast rows; fail closed on truncation."""
    if not isinstance(data, dict) or data.get("mode") != "planning_only" or data.get("order_submission") is not False:
        raise ValueError("source is not a read-only supply forecast")
    if data.get("items_truncated") is True:
        raise ValueError("forecast items are truncated")
    day = _text(data.get("date"), "date", 10)
    date.fromisoformat(day)
    if not isinstance(data.get("items"), list) or not isinstance(data.get("baskets"), list):
        raise ValueError("forecast rows are unavailable")
    suppliers = data.get("suppliers")
    if not isinstance(suppliers, dict):
        raise ValueError("supplier policy is unavailable")
    if any(not isinstance(x, dict) or x.get("lines_truncated") is True for x in data["baskets"]):
        raise ValueError("supplier basket is truncated")

    basket_by_supplier = {}
    for basket in data["baskets"]:
        code = _text(basket.get("supplier"), "supplier code", 50)
        if code in basket_by_supplier:
            raise ValueError("duplicate supplier basket")
        basket_by_supplier[code] = basket

    grouped = defaultdict(list)
    blocked = []
    supplier_checks = []
    seen = set()
    for item in data["items"]:
        if not isinstance(item, dict):
            raise ValueError("invalid forecast item")
        status = item.get("planning_status")
        reasons = _reasons(item.get("reasons", []))
        if status != "recommended":
            if reasons:
                blocked.append([
                    _text(str(item.get("product_id", "—")), "product id", 80),
                    _text(str(item.get("name", "Без названия")), "product name", 180),
                    _text(str(item.get("supplier") or "не подтверждён"), "supplier", 100),
                    "—",
                    "; ".join(reasons),
                ])
            continue

        qty = item.get("suggested_qty")
        if type(qty) is not int or qty <= 0:
            raise ValueError("recommended line has no positive integer quantity")
        code = _text(item.get("supplier"), "supplier code", 50)
        policy = suppliers.get(code)
        if not isinstance(policy, dict) or code not in basket_by_supplier:
            raise ValueError("recommended line has no confirmed supplier basket")
        product_id = _text(str(item.get("product_id")), "product id", 80)
        if (code, product_id) in seen:
            raise ValueError("duplicate recommended product")
        seen.add((code, product_id))
        name = _text(item.get("name"), "product name", 180)
        unit = _text(item.get("unit"), "unit", 40)
        price = _money(item.get("historical_unit_price"))
        balance = _decimal(item.get("balance"), "balance", allow_negative=True)
        line_total = (price * qty).quantize(CENT) if price is not None else None
        price_date = _text(str(item.get("price_date") or "не найдена"), "price date", 40)
        note = "Историческая цена, не оферта" if price is not None else "Проверить цену и упаковку"
        grouped[code].append({
            "product_id": product_id,
            "name": name,
            "quantity": qty,
            "unit": unit,
            "balance": balance,
            "price": price,
            "price_date": price_date,
            "line_total": line_total,
            "note": note,
        })

    if len(grouped) > 8:
        raise ValueError("too many supplier sheets for one draft")

    summary = [["Поставщик", "Позиций", "Ориентировочная сумма, ₽", "Минимум, ₽", "Статус и проверки"]]
    tables = []
    all_lines = 0
    all_totals = []
    for code in sorted(grouped, key=lambda x: str(suppliers[x].get("name", x)).casefold()):
        policy = suppliers[code]
        basket = basket_by_supplier[code]
        supplier_name = _text(policy.get("name", basket.get("name", code)), "supplier name", 100)
        lines = sorted(grouped[code], key=lambda x: x["name"].casefold())
        all_lines += len(lines)
        prices_known = all(x["line_total"] is not None for x in lines)
        total = sum((x["line_total"] for x in lines if x["line_total"] is not None), Decimal(0)) if prices_known else None
        all_totals.append(total)
        minimum = _money(basket.get("minimum_rub", policy.get("minimum_rub")))
        checks = _reasons(basket.get("reasons", []))
        if not prices_known:
            checks.append("нет сопоставимой исторической цены по всем строкам")
        if minimum is not None and total is not None and total < minimum:
            checks.append("ниже минимальной суммы; не дополнять без потребности")
        checks = list(dict.fromkeys(checks))
        summary.append([
            supplier_name,
            len(lines),
            _fmt_money(total),
            _fmt_money(minimum),
            "; ".join(checks) if checks else "Черновик, требуется проверка перед заказом",
        ])
        rows = [[
            "ID товара", "Наименование", "Количество", "Ед.",
            "Расчётный остаток", "Историческая цена, ₽", "Дата цены",
            "Ориентировочная сумма, ₽", "Комментарий",
        ]]
        for line in lines:
            rows.append([
                line["product_id"], line["name"], line["quantity"], line["unit"],
                _fmt_number(line["balance"]), _fmt_money(line["price"]),
                line["price_date"], _fmt_money(line["line_total"]), line["note"],
            ])
        tables.append({"name": supplier_name, "rows": rows})
        for reason in checks:
            supplier_checks.append(["—", supplier_name, "проверка поставщика", "—", reason])

    if not grouped:
        summary.append(["—", 0, "н/д", "н/д", "Нет позиций с подтверждённым поставщиком и рассчитанным количеством."])

    tables.insert(0, {"name": "Сводка", "rows": summary})
    review_rows = blocked + supplier_checks
    if not review_rows:
        review_rows.append(["—", "—", "—", "—", "Блокирующих позиций и проверок поставщика не обнаружено в переданном срезе."])
    tables.append({"name": "Требует проверки", "rows": [
        ["ID товара", "Позиция", "Поставщик / область", "Количество", "Причина"], *review_rows
    ]})

    coverage = data.get("coverage", {})
    if not isinstance(coverage, dict):
        coverage = {}
    coverage_text = ", ".join(f"{n} дн.: {coverage.get(str(n), 0)}" for n in (7, 30, 90))
    stock_at = _text(str(data.get("stock_at") or "неизвестно"), "stock timestamp", 80)
    catalog_at = _text(str(data.get("catalog_at") or "неизвестно"), "catalog timestamp", 80)
    horizon = data.get("horizon_days")
    if type(horizon) is not int or not 1 <= horizon <= 90:
        raise ValueError("invalid forecast horizon")
    calendar = data.get("calendar_available") is True
    query = _text(query, "query", 150, allow_empty=True)
    grand_total = sum(all_totals, Decimal(0)) if all(x is not None for x in all_totals) and all_totals else None
    sections = [
        {"heading": "Статус документа", "paragraphs": [
            "Внутренний черновик для проверки владельцем. Это НЕ заказ поставщику.",
            "Ни одна строка не отправлена поставщику; резервирование товара, запись в iiko и оплата не выполнялись.",
            "В корзины включены только позиции с положительным расчётным количеством и подтверждённым маршрутом к поставщику. Неподтверждённые позиции вынесены на отдельный лист.",
            "Минимальные суммы поставщиков не добиваются лишними товарами. Если порог не достигнут, это отмечено как проверка.",
        ]},
        {"heading": "Источники и метод", "paragraphs": [
            f"Дата расчёта: {day} МСК. Снимок остатков: {stock_at}. Справочник товаров: {catalog_at}.",
            f"Покрытие продаж: {coverage_text}. Горизонт планирования: {horizon} дней после поставки.",
            str(data.get("method") or "Метод прогноза не указан."),
            "Остатки — консолидированная бухгалтерская оценка, не физический пересчёт. Историческая цена не является актуальной офертой поставщика.",
            "Календарная поправка на турниры: " + ("доступна в источнике." if calendar else "недоступна; прогноз без турнирной поправки."),
            ("Фильтр: " + query + ".") if query else "Фильтр по поставщику/товару не задан; показаны все доступные корзины.",
        ]},
    ]
    if data.get("off_ledger_items"):
        sections.append({"heading": "Вне реестра", "paragraphs": [
            "В политике поставок есть позиции вне основного реестра. Они не добавлялись в заказ и требуют отдельной ручной проверки."
        ]})
    return {"title": f"Черновик закупки {day}", "sections": sections, "tables": tables}, {
        "supplier_count": len(grouped),
        "line_count": all_lines,
        "blocked_product_count": len(blocked),
        "supplier_check_count": len(supplier_checks),
        "review_count": len(review_rows),
        "estimated_total": _fmt_money(grand_total),
    }
