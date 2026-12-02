"""Read-only operational feeds; rolling window snapshots, not incremental sums."""
from datetime import timedelta
from .iiko import MSK

WINDOW_DAYS = 7
DOCUMENT_PATHS = {
    "invoices": "/api/inventory/v1/incoming_invoice/list",
    "writeoffs": "/api/inventory/v2/writeoff_document/list",
}
DOC_FIELDS = ("documentId", "date", "number", "processed", "deleted",
              "dateModified", "sumWithoutVat", "sum", "revision")
ITEM_FIELDS = ("productId", "product", "amount", "quantity", "amountUnitId",
               "unitId", "storeId", "storageId", "price", "sum", "sumWithoutVat",
               "cost", "costSum", "amountUnit", "containerId", "actualAmount",
               "priceWithoutVat", "num", "productArticle", "isAdditionalExpense", "vatPercent")
SALES_GROUP = ["OpenDate.Typed", "DishId", "DishName", "DishCategory",
               "Storned", "OrderDeleted", "DeletedWithWriteoff"]
SALES_SUM = ["DishAmountInt", "DishDiscountSumInt", "DishReturnSum",
             "ProductCostBase.ProductCost"]


def _scalar(value):
    return value is None or type(value) in (str, int, float, bool)


def _select(row, fields):
    if not isinstance(row, dict):
        raise ValueError("Invalid source row")
    return {k: row[k] for k in fields if k in row and _scalar(row[k])}


def _reference(value):
    if isinstance(value, dict):
        return _select(value, ("id", "productId", "name", "code"))
    return value if _scalar(value) else None


def collect_feed(client, org, job, at, *, date_from=None, date_to=None):
    today = at.astimezone(MSK).date()
    start = (date_from or today - timedelta(days=WINDOW_DAYS)).isoformat()
    end = (date_to or today).isoformat()
    if start >= end:
        raise ValueError("Invalid date window")
    window = {"from": start, "to": end}
    if job == "sales":
        response = client.read("/api/reporting/v1/olap/get", {
            "reportType": "SALES",
            "aggregateFields": SALES_SUM,
            "groupByRowFields": SALES_GROUP,
            "filters": [
                {"name": "OpenDate.Typed", "filterType": "DateRange",
                 "periodType": "CUSTOM", **window},
                {"name": "Organization.Id", "filterType": "IncludeValues",
                 "values": [org]},
            ],
        })
        rows = response.get("data") if isinstance(response, dict) else None
        if not isinstance(rows, list):
            raise ValueError("Invalid sales response")
        data = []
        seen = set()
        for row in rows:
            clean = _select(row, SALES_GROUP + SALES_SUM)
            if not all(key in clean for key in SALES_GROUP + SALES_SUM):
                raise ValueError("Incomplete sales row")
            key = tuple(clean[k] for k in SALES_GROUP)
            if key in seen:
                raise ValueError("Duplicate sales group")
            seen.add(key)
            data.append(clean)
        return {"window": [window], "sales": data}
    if job not in DOCUMENT_PATHS:
        raise ValueError("Unknown feed")
    payload = {"organizationId": org, **window}
    if job == "invoices":
        payload["returnFullDetails"] = True
    rows = client.read(DOCUMENT_PATHS[job], payload)
    if not isinstance(rows, list):
        raise ValueError("Invalid document response")
    data, seen = [], set()
    for row in rows:
        clean = _select(row, DOC_FIELDS)
        key = clean.get("documentId")
        if not isinstance(key, str) or not key or key in seen:
            raise ValueError("Missing or duplicate document ID")
        seen.add(key)
        for ref in ("counteragent", "storageFrom", "expenseAccount"):
            if ref in row:
                clean[ref] = _reference(row[ref])
        if "assignedStores" in row and isinstance(row["assignedStores"], list):
            clean["assignedStores"] = [_reference(v) for v in row["assignedStores"]]
        if job == "invoices":
            items = row.get("items")
            if not isinstance(items, list):
                raise ValueError("Invoice detail missing")
            clean["items"] = []
            for item in items:
                line = _select(item, ITEM_FIELDS)
                for ref in ("product", "amountUnit", "store", "storage"):
                    if ref in item:
                        line[ref] = _reference(item[ref])
                # Keep only key names for later schema inspection, not unknown values.
                line["_source_fields"] = sorted(item)
                clean["items"].append(line)
        data.append(clean)
    return {"window": [window], job: data}
