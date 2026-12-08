"""Read-only daily iiko writeoff-deletion audit; owner-private delivery only.

Accounting day is OpenDate.Typed. Only explicitly DELETED_WITH_WRITEOFF
positions trigger the report; deleted-without-writeoff and ordinary inventory
writeoff documents are not this event. Preserve full affected-order context
without storing unrelated orders or exposing customer data to an LLM/log.
"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import io
import json
import re
import sqlite3

from .iiko import IikoError, MSK
from .iiko_feeds import collect_feed
from .iiko_analytics import open_readonly

JOB = "deletion_audit"
WITH = "DELETED_WITH_WRITEOFF"
WITHOUT = "DELETED_WITHOUT_WRITEOFF"
ACTIVE = "NOT_DELETED"
STATUSES = {WITH, WITHOUT, ACTIVE}
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
REQUIRED = (
    "OpenDate.Typed", "DishId", "DishName", "Storned", "OrderDeleted",
    "DeletedWithWriteoff", "OrderNum", "OpenTime", "CloseTime",
    "Delivery.CustomerName", "Delivery.CustomerCardNumber", "DishServicePrintTime",
)
MEASURES = ("DishAmountInt", "DishDiscountSumInt", "ProductCostBase.ProductCost")
# Only select optional fields actually advertised by the authorized OLAP metadata.
# A waiter is NOT necessarily the employee who deleted the position.
OPTIONAL = {
    "order_id": ("OrderId", "OrderUniqId", "Order.Id"),
    "deleted_at": ("DishDeleteTime", "DishDeletedTime", "DishDeletionTime", "DeleteTime"),
    "deleted_by": ("DishDeleteUser", "DishDeletedBy", "DishDeletionUser", "DeletedBy"),
    "reason": ("DishDeleteReason", "DishDeletionReason", "DeleteReason", "DeletionReason"),
    "waiter": ("WaiterName", "Waiter.Name", "OrderWaiterName"),
    "cashier": ("CashierName", "Cashier.Name"),
    "comment": ("DishComment", "OrderComment"),
}
# The generic DeleteTime/DeletedBy/DeleteReason fields must be explicitly
# labelled as a DISH/POSITION deletion in the metadata, not order deletion.
GENERIC = {"DeleteTime", "DeletedBy", "DeleteReason", "DeletionReason"}


def _metadata_fields(value):
    """Recognize common keyed/list column schemas without guessing data fields."""
    out = {}
    def visit(x):
        if isinstance(x, list):
            for item in x:
                visit(item)
        elif isinstance(x, dict):
            for k, v in x.items():
                if isinstance(v, dict):
                    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]{0,100}", k):
                        if any(a in v for a in ("name", "title", "displayName", "canGroup", "groupingAllowed", "description")):
                            out[k] = v
                    visit(v)
                elif isinstance(v, list):
                    visit(v)
            for k in ("id", "field", "fieldName", "code", "columnName"):
                n = x.get(k)
                if isinstance(n, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]{0,100}", n):
                    out[n] = x
            n = x.get("name")
            if isinstance(n, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]{0,100}", n):
                out.setdefault(n, x)
    visit(value)
    return out


def _optional_fields(client):
    try:
        meta = client.read("/api/reporting/v1/olap/columns/get", {"reportType": "SALES"})
    except IikoError as exc:
        # Never continue on authorization/rate-limit failure.
        if exc.status in (401, 403, 429, 503):
            raise
        return {}
    fields = _metadata_fields(meta)
    result = {}
    for kind, choices in OPTIONAL.items():
        for key in choices:
            item = fields.get(key)
            if item is None or not (item.get("canGroup") is True or item.get("groupingAllowed") is True) or item.get("canGroup") is False or item.get("groupingAllowed") is False:
                continue
            label = " ".join(str(item.get(k, "")) for k in ("name", "title", "displayName", "description")).casefold()
            if key in GENERIC and not any(w in label for w in ("блюд", "позиц", "dish", "item")):
                continue
            result[kind] = key
            break
    return result


def _num(value):
    if value is None or isinstance(value, bool):
        raise ValueError("Missing or invalid measure")
    x = Decimal(str(value))
    if not x.is_finite():
        raise ValueError("Nonfinite measure")
    return x


def _text(value):
    if value is None:
        return ""
    if not isinstance(value, (str, int, float, bool)):
        raise ValueError("Invalid source field")
    return str(value)


def _key(row):
    # Same dimensions in the independent accounting summary and detailed query.
    return tuple(_text(row.get(k)) for k in
                 ("DishId", "DishName", "DeletedWithWriteoff", "OrderDeleted", "Storned"))


def _reconcile(summary, details):
    def counts(rows):
        totals = Counter()
        marked = set()
        for row in rows:
            status = row.get("DeletedWithWriteoff")
            if status not in STATUSES or row.get("OrderDeleted") not in (ACTIVE, "DELETED"):
                raise ValueError("Unknown iiko deletion status")
            if not row.get("DishName"):
                raise ValueError("Missing dish name")
            key = _key(row)
            totals[key] += _num(row["DishAmountInt"])
            if status == WITH:
                marked.add(key)
        return totals, marked
    a, flags_a = counts(summary)
    b, flags_b = counts(details)
    if flags_a != flags_b or any(a[k] != b[k] for k in a.keys() | b.keys()):
        raise ValueError("Independent summary and detailed OLAP disagree")


def _order_key(row, fields):
    stable = _text(row.get(fields.get("order_id", "")))
    if stable:
        return ("id", stable)
    num, opened = _text(row.get("OrderNum")), _text(row.get("OpenTime"))
    if num and opened:
        return ("order", num, opened)
    return None


def collect(client, org, at, *, day=None):
    """Two independent read-only OLAP views of the same completed business day."""
    today = at.astimezone(MSK).date()
    day = day or today - timedelta(days=1)
    if day >= today:
        raise ValueError("Completed accounting day required")
    end = day + timedelta(days=1)
    summary = collect_feed(client, org, "sales", at, date_from=day, date_to=end)["sales"]
    optional = _optional_fields(client)
    fields = list(dict.fromkeys([*REQUIRED, *optional.values()]))
    raw = client.read("/api/reporting/v1/olap/get", {
        "reportType": "SALES", "aggregateFields": list(MEASURES),
        "groupByRowFields": fields,
        "filters": [
            {"name": "OpenDate.Typed", "filterType": "DateRange", "periodType": "CUSTOM",
             "from": day.isoformat(), "to": end.isoformat()},
            {"name": "Organization.Id", "filterType": "IncludeValues", "values": [org]},
        ],
    })
    rows = raw.get("data") if isinstance(raw, dict) else None
    if not isinstance(rows, list) or len(rows) > 25000:
        raise ValueError("Invalid or oversized detail OLAP")
    detail = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid detail row")
        if _text(row.get("OpenDate.Typed"))[:10] != day.isoformat():
            raise ValueError("Wrong accounting day")
        if any(k not in row for k in ("DishId", "DishName", "DeletedWithWriteoff", "OrderDeleted", "Storned", "DishAmountInt")):
            raise ValueError("Incomplete detail OLAP")
        key = tuple(_text(row.get(k)) for k in fields)
        if key in seen:
            raise ValueError("Duplicate detail group")
        seen.add(key)
        # Keep raw identity and timestamps; do not manufacture a deletion time.
        clean = {k: _text(row.get(k)) for k in fields}
        for k in MEASURES:
            clean[k] = str(_num(row[k])) if row.get(k) is not None else ""
        detail.append(clean)
    _reconcile(summary, detail)
    flagged = [i for i, row in enumerate(detail) if row["DeletedWithWriteoff"] == WITH]
    affected = {_order_key(detail[i], optional) for i in flagged} - {None}
    groups = defaultdict(list)
    for i, row in enumerate(detail):
        key = _order_key(row, optional)
        if key in affected:
            groups[key].append((i, row))
        elif i in flagged:
            groups[("unlinked", str(i))].append((i, row))
    context = []
    for key, group in sorted(groups.items()):
        names = {_text(r.get("Delivery.CustomerName")) for _, r in group} - {""}
        cards = {_text(r.get("Delivery.CustomerCardNumber")) for _, r in group} - {""}
        for i, row in group:
            data = dict(row)
            # Restore identity only from the same unambiguous order; note provenance.
            notes = []
            if key[0] == "unlinked":
                notes.append("Не удалось однозначно связать с заказом")
            for field, values in (("Delivery.CustomerName", names), ("Delivery.CustomerCardNumber", cards)):
                if len(values) > 1:
                    notes.append("Разные значения " + ("имени" if field.endswith("Name") else "карты") + " в заказе")
                elif not data.get(field) and len(values) == 1:
                    data[field] = next(iter(values))
                    notes.append("Имя из того же заказа" if field.endswith("Name") else "Карта из того же заказа")
            data["_context"] = " / ".join(notes)
            data["_group"] = json.dumps(key, ensure_ascii=False)
            context.append(data)
    removed = [r for r in context if r["DeletedWithWriteoff"] == WITH]
    if len(removed) != len(flagged):
        raise ValueError("Lost deletion detail")
    return {"window": [{"from": day.isoformat(), "to": end.isoformat()}],
            "deletions": removed, "orders": context,
            "metadata": [{"optional": optional, "accounting_day": day.isoformat(),
                          "verified": True, "source": "iiko OLAP (SALES), OpenDate.Typed",
                          "snapshot_at": at.isoformat(),
                          "unlinked_rows": sum(1 for r in removed if r["_group"].startswith('[\"unlinked\"'))}]}


def workbook(payload):
    """Create an owner-only workbook using the existing JACK XLSX runtime."""
    import xlsxwriter
    meta = payload["metadata"][0]
    day = meta["accounting_day"]
    optional = meta["optional"]
    buffer = io.BytesIO()
    columns = [
        ("Имя", "Delivery.CustomerName", 24), ("Номер заказа", "OrderNum", 16),
        ("Номер карты", "Delivery.CustomerCardNumber", 19), ("Блюдо", "DishName", 32),
        ("Время удаления", optional.get("deleted_at"), 23),
        ("Время позиции (печать)", "DishServicePrintTime", 24),
        ("Кол-во", "DishAmountInt", 12), ("Себестоимость, ₽", "ProductCostBase.ProductCost", 18),
        ("Сумма OLAP, ₽", "DishDiscountSumInt", 17),
        ("Удалил (если доступно)", optional.get("deleted_by"), 24),
        ("Причина удаления", optional.get("reason"), 32),
        ("Официант / ответственный заказа", optional.get("waiter"), 26),
        ("Кассир заказа", optional.get("cashier"), 22),
        ("Открытие заказа", "OpenTime", 24), ("Закрытие заказа", "CloseTime", 24),
        ("Статус позиции", "DeletedWithWriteoff", 30), ("Статус заказа", "OrderDeleted", 20),
        ("Сторно", "Storned", 12), ("ID заказа", optional.get("order_id"), 38),
        ("Примечание к данным", "_context", 42),
    ]
    if optional.get("comment"):
        columns.append(("Комментарий iiko", optional["comment"], 36))
    with xlsxwriter.Workbook(buffer, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False}) as wb:
        header = wb.add_format({"bold": True, "bg_color": "#233449", "font_color": "white", "text_wrap": True, "valign": "vcenter"})
        title = wb.add_format({"bold": True, "font_size": 14, "font_color": "#233449"})
        number = wb.add_format({"num_format": "#,##0.00"})
        red = wb.add_format({"bg_color": "#FCE4D6"})
        red_number = wb.add_format({"bg_color": "#FCE4D6", "num_format": "#,##0.00"})
        for tab, rows in (("Удаления со списанием", payload["deletions"]), ("Полные заказы", payload["orders"])):
            sh = wb.add_worksheet(tab)
            sh.write(0, 0, "JACK • Контроль удалений со списанием • " + day, title)
            sh.write_row(2, 0, [c[0] for c in columns], header)
            sh.set_row(2, 36)
            for j, (_, _, width) in enumerate(columns):
                sh.set_column(j, j, width)
            for i, row in enumerate(rows, 3):
                flagged = row["DeletedWithWriteoff"] == WITH
                for j, (_, field, _) in enumerate(columns):
                    value = row.get(field, "") if field else ""
                    if field in MEASURES and value != "":
                        sh.write_number(i, j, float(_num(value)), red_number if flagged else number)
                    else:
                        sh.write_string(i, j, str(value or "н/д"), red if flagged else None)
            sh.freeze_panes(3, 4)
            sh.autofilter(2, 0, max(2, len(rows) + 2), len(columns) - 1)
        sh = wb.add_worksheet("Контроль")
        sh.set_column(0, 0, 32); sh.set_column(1, 1, 100)
        sh.write_row(0, 0, ["Показатель", "Значение"], header)
        notes = [
            ("Отчётный день", day), ("Источник", meta["source"]),
            ("Выгрузка", meta["snapshot_at"]), ("Сверка с независимым OLAP", "Пройдена"),
            ("Строк со списанием", len(payload["deletions"])),
            ("Затронутых заказов / групп", len({r["_group"] for r in payload["deletions"]})),
            ("Строк с неполной связью заказа", meta["unlinked_rows"]),
            ("Дата / время", "День учёта iiko, время как в OLAP. Время печати позиции не является временем удаления."),
            ("Время удаления", optional.get("deleted_at", "Не предоставлено источником")),
            ("Кто удалил", optional.get("deleted_by", "Не предоставлено источником. Официант не обязательно удалял позицию.")),
            ("Причина", optional.get("reason", "Не предоставлена источником")),
            ("Себестоимость", "Исходная мера OLAP; не бухгалтерское подтверждение фактического ущерба."),
            ("Контекст", "Все строки затронутых заказов в пределах отчётного дня. Пустые поля не додумываются."),
        ]
        for i, values in enumerate(notes, 1):
            sh.write_row(i, 0, values)
        sh.freeze_panes(1, 0)
    return buffer.getvalue()


def _snapshot(db_path, org, day):
    with open_readonly(db_path) as db:
        row = db.execute("SELECT payload FROM iiko_sync_runs WHERE organization_id=? AND job=? AND status='ok' AND slot_at>=? AND slot_at<? ORDER BY slot_at DESC LIMIT 1",
                         (org, JOB,
                          datetime.combine(day + timedelta(days=1), datetime.min.time(), MSK).astimezone(timezone.utc).isoformat(),
                          datetime.combine(day + timedelta(days=2), datetime.min.time(), MSK).astimezone(timezone.utc).isoformat())).fetchone()
    if not row:
        return None
    data = json.loads(row[0])
    if data["metadata"][0]["accounting_day"] != day.isoformat() or data["metadata"][0]["verified"] is not True:
        raise ValueError("Wrong or unverified audit day")
    return data


def queue_daily(store, settings, db_path, org, local):
    """One owner-private delivery per completed day, independent of tournaments."""
    if not settings.sending_enabled or local.astimezone(MSK).hour < 13:
        return False
    local = local.astimezone(MSK)
    day = local.date() - timedelta(days=1)
    key = "iiko-deletion:" + day.isoformat()
    doc_key = "files:doc:" + key
    if store.conn.execute("SELECT 1 FROM outgoing WHERE event_key IN (?,?)", (key, doc_key)).fetchone():
        return False
    try:
        data = _snapshot(db_path, org, day)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        data = None
    owner = settings.owner_user_id
    if data is None:
        # Give the credentialed scheduler time to finish a noon retry; never say zero.
        if local.hour > 13 or local.minute >= 15:
            with store.conn:
                store.queue("iiko-deletion-error:" + day.isoformat(), owner,
                            f"JACK • удаления со списанием • {day:%d.%m.%Y}\nДанные не подтверждены. Отчёт будет доступен только после успешной сверки.")
        return False
    with store.conn:
        if not data["deletions"]:
            store.queue(key, owner, f"JACK • удаления со списанием • {day:%d.%m.%Y}\nПо сверенной выгрузке iiko удалений со списанием нет.")
        else:
            from .filedesk import enqueue
            n = len(data["deletions"])
            orders = len({r["_group"] for r in data["deletions"]})
            enqueue(store, key, owner, "JACK_deletions_" + day.isoformat() + ".xlsx", workbook(data),
                    f"JACK • удаления со списанием • {day:%d.%m.%Y}\nСтрок: {n}; затронутых заказов / групп: {orders}. Полные заказы и исходные статусы в Excel. Только для владельца.")
    return True
