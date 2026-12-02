"""Read-only reconciliation diagnostic. No raw comments, codes or fingerprints in output."""
from __future__ import annotations

import argparse
import hmac
import json
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from .iiko import IikoClient, load_credentials, MSK
from .jackside import BASE, JacksideClient, JacksideError

GROUPS = (
    "OpenDate.Typed", "OpenTime", "CloseTime", "DishServicePrintTime",
    "UniqOrderId.Id", "ItemSaleEvent.Id", "OrderNum", "DishId", "DishName",
    "Comment", "DiscountPercent", "WaiterName", "Storned",
    "OrderDeleted", "DeletedWithWriteoff",
)
SUMS = ("DishAmountInt", "DishSumInt", "DishDiscountSumInt",
        "DishReturnSum", "ProductCostBase.ProductCost")


def fetch_items(client, org, start, end):
    if not org or start >= end or (end - start).days > 31:
        raise ValueError("Invalid report period")
    data = client.read("/api/reporting/v1/olap/get", {
        "reportType": "SALES",
        "aggregateFields": list(SUMS),
        "groupByRowFields": list(GROUPS),
        "filters": [
            {"name": "OpenDate.Typed", "filterType": "DateRange",
             "periodType": "CUSTOM", "from": start.isoformat(), "to": end.isoformat()},
            {"name": "Organization.Id", "filterType": "IncludeValues", "values": [org]},
        ],
    })
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Invalid sales response")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not all(k in row for k in GROUPS + SUMS):
            raise ValueError("Incomplete sales row")
        ident = row["ItemSaleEvent.Id"]
        if not isinstance(ident, str) or not ident or ident in seen:
            raise ValueError("Missing or repeated item ID")
        seen.add(ident)
    return rows


def closed_cards(client):
    if "vault.reconciliation.read" not in client.get("/capabilities").get("scopes", []):
        raise JacksideError("reconciliation scope missing")
    result, after = [], 0
    for _ in range(500):
        p = client.get(f"/vault/reconciliation?limit=500&after_id={after}")
        batch, more = p.get("items"), p.get("has_more")
        if not isinstance(batch, list) or type(more) is not bool or len(batch) > 500:
            raise JacksideError("invalid reconciliation page")
        for r in batch:
            if (not isinstance(r, dict) or type(r.get("id")) is not int
                    or r["id"] <= after or r.get("status") not in
                    {"redeemed", "cancelled", "expired"} or "code_fingerprint" not in r):
                raise JacksideError("invalid reconciliation card")
            if r["code_fingerprint"] is not None and (
                not isinstance(r["code_fingerprint"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", r["code_fingerprint"])
            ):
                raise JacksideError("invalid fingerprint")
            after = r["id"]
            result.append(r)
        if p.get("next_cursor") != (after if batch else None):
            raise JacksideError("invalid reconciliation cursor")
        if not more:
            return result
        if not batch:
            raise JacksideError("empty continuation")
    raise JacksideError("reconciliation page limit")


def stamp(value, *, local=False):
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            if not local:
                return None
            dt = dt.replace(tzinfo=MSK)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def decimal(value):
    try:
        n = Decimal(str(value))
        return n if n.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def probe(rows, cards, catalog, token):
    """Match only exact four-digit comments. No approved product mapping yet."""
    key = hmac.digest(token.encode(), b"jackside/reconciliation/key/v1", "sha256")
    titles = {r["id"]: r["title"] for r in catalog}
    stats = Counter()
    details = []
    linked = Counter()
    for row in rows:
        stats["items"] += 1
        comment = row.get("Comment")
        if not isinstance(comment, str) or not re.fullmatch(r"[0-9]{4}", comment.strip()):
            continue
        stats["exact_code_items"] += 1
        code = comment.strip()
        printed = stamp(row.get("DishServicePrintTime"), local=True)
        matches, same_code = [], []
        for card in cards:
            fp = card["code_fingerprint"]
            if not fp:
                continue
            digest = hmac.digest(key, f"card:{card['id']}:{code}".encode(), "sha256").hex()
            if not hmac.compare_digest(digest, fp):
                continue
            same_code.append(card)
            start, end = stamp(card.get("activated_at")), stamp(card.get("activation_expires_at"))
            if printed is not None and start is not None and end is not None and start <= printed <= end:
                matches.append(card)
        status = ("unique_time_candidate" if len(matches) == 1 else
                  "ambiguous_time_candidates" if len(matches) > 1 else
                  "code_only_review" if same_code else "no_closed_card_match")
        stats[status] += 1
        gross, net, qty, returned = (decimal(row.get(k)) for k in
            ("DishSumInt", "DishDiscountSumInt", "DishAmountInt", "DishReturnSum"))
        clean = (row.get("Storned") == "FALSE" and
                 row.get("OrderDeleted") == "NOT_DELETED" and
                 row.get("DeletedWithWriteoff") == "NOT_DELETED" and
                 returned == 0)
        free = (gross is not None and gross > 0 and net == 0 and
                decimal(row.get("DiscountPercent")) == 1)
        if len(matches) == 1:
            linked[matches[0]["id"]] += 1
        details.append({
            "result": status, "accounting_day": row.get("OpenDate.Typed"),
            "iiko_product": row.get("DishName"), "iiko_product_id": row.get("DishId"),
            "card_ids": [c["id"] for c in matches or same_code],
            "rewards": [titles.get(c.get("catalog_reward_id"), "unknown") for c in matches or same_code],
            "card_statuses": [c["status"] for c in matches or same_code],
            "clean_status": clean, "full_discount": free, "quantity_one": qty == 1,
            "print_time_available": printed is not None,
        })
    stats["cards_with_repeated_candidate"] = sum(n > 1 for n in linked.values())
    stats["closed_cards"] = len(cards)
    stats["cards_with_fingerprint"] = sum(bool(c["code_fingerprint"]) for c in cards)
    return {"stats": dict(stats), "candidates": details,
            "note": "Diagnostic only; product mapping and historical coverage not approved."}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--credentials", required=True)
    parser.add_argument("--organization", required=True)
    parser.add_argument("--days", type=int, default=7)
    args = parser.parse_args()
    if not 1 <= args.days <= 31:
        parser.error("days must be 1..31")
    try:
        token = os.environ["HJOPS_JACKSIDE_API_TOKEN"]
        js = JacksideClient(token, os.getenv("HJOPS_JACKSIDE_API_URL", BASE))
        iiko = IikoClient(load_credentials(args.credentials))
        end = datetime.now(MSK).date()
        start = end - timedelta(days=args.days)
        items = fetch_items(iiko, args.organization, start, end)
        cards = closed_cards(js)
        catalog = js.pages("catalog")
        print("Accounting period:", start, end, "(end exclusive)")
        print(json.dumps(probe(items, cards, catalog, token), ensure_ascii=False, indent=2))
    except Exception as exc:
        # Never log comments, credentials, fingerprints or arbitrary responses.
        raise SystemExit("Reconciliation probe failed: " + type(exc).__name__) from None


if __name__ == "__main__":
    main()
