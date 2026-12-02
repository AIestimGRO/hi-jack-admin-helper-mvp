"""Read-only financial account movements and supplier directory (no personal contacts)."""
from datetime import timedelta
from .iiko import MSK
from .iiko_feeds import _select


def collect_directory(client):
    suppliers = client.pages("/api/inventory/v1/counteragents/list", {}, key="counteragents")
    # Account list uses count (returned page count), not totalCount.
    accounts, seen = [], set()
    for offset in range(0, 10000, 100):
        page = client.read("/api/finance/v1/account/list",
                           {"filters": [], "limit": 100, "offset": offset})
        rows = page.get("accounts") if isinstance(page, dict) else None
        if not isinstance(rows, list) or len(rows) > 100 or page.get("offset", offset) != offset:
            raise ValueError("Invalid account page")
        for row in rows:
            key = row.get("id")
            if not isinstance(key, str) or not key or key in seen:
                raise ValueError("Invalid account ID")
            seen.add(key)
            accounts.append(_select(row, ("id", "name", "type", "parentId", "isDeleted")))
        if len(rows) < 100:
            break
    else:
        raise ValueError("Account page limit reached")
    return {"suppliers": [_select(s, ("id", "name", "code", "supplierType"))
                          for s in suppliers if s.get("supplier") and not s.get("isDeleted")],
            "accounts": accounts}


def collect_finance(client, org, at, accounts):
    today = at.astimezone(MSK).date()
    window = {"from": (today - timedelta(days=7)).isoformat(), "to": today.isoformat()}
    data = []
    # Account-side totals are not additive across accounts (double-entry).
    for account in accounts:
        if account.get("isDeleted"):
            continue
        aid = account["id"]
        response = client.read("/api/finance/v1/account-posting/list",
                               {"accountId": aid, "organizationIds": [org], **window})
        if not isinstance(response, dict) or response.get("accountId") != aid:
            raise ValueError("Invalid financial account response")
        rows = response.get("postings")
        if not isinstance(rows, list):
            raise ValueError("Invalid postings response")
        entry = _select(response, ("accountId", "openingBalanceAmount", "periodChangeAmount"))
        entry["name"] = account.get("name")
        entry["type"] = account.get("type")
        entry["postings"] = [_select(r, ("postingId", "documentAt", "postedAt",
            "postingAmount", "isCreditSide", "correspondingAccountId",
            "cashFlowCategoryId", "postingType", "balanceAmount")) for r in rows]
        data.append(entry)
    return {"window": [window], "finance": data}
