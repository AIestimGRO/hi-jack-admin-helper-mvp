"""Read-only inventory discrepancy audit for explicitly linked parallel SKUs.

The result is an unverified physical-count estimate, NOT a saleable balance,
stock correction, purchasing input, or authorization to bypass marking.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation


def _name(value):
    return " ".join(str(value or "").casefold().replace("ё", "е").split())


def _parallel_name(value):
    name = _name(value)
    # Recognize explicit wording and compact suffixes as audit candidates.
    # A candidate is not a confirmed identity or a saleable balance.
    pattern = r"^(?:бш|без штрихкода)[\s:._-]+|[\s:._-]*бш$|[\s:._-]+без штрихкода$"
    stripped = re.sub(pattern, "", name).strip()
    return stripped if stripped != name and stripped else None


def _products(products):
    index = {}
    for p in products:
        key = p.get("productId")
        if not isinstance(key, str) or not key or key in index:
            raise ValueError("Invalid or duplicate product ID")
        if not p.get("isDeleted"):
            index[key] = p
    return index


def _same_unit(a, b):
    return bool(a.get("amountUnitId")) and a["amountUnitId"] == b.get("amountUnitId")


def candidate_pairs(products, *, standalone_ids=()):
    """Propose exact name/unit matches; never approve them automatically."""
    index = _products(products)
    result = []
    standalone_ids = set(standalone_ids)
    for pid, p in index.items():
        name = _parallel_name(p.get("name"))
        if name is None:
            continue
        matches = [mid for mid, m in index.items()
                   if mid != pid and m.get("type") != "OUTER"
                   and p.get("type") != "OUTER" and _parallel_name(m.get("name")) is None
                   and _name(m.get("name")) == name and _same_unit(m, p)]
        result.append({"parallel_id": pid, "candidate_ids": sorted(matches),
                       "status": ("standalone" if pid in standalone_ids and not matches
                                  else "review_required")})
    return result


def _quantity(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("Missing or invalid quantity")
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("Invalid quantity") from None
    if not result.is_finite():
        raise ValueError("Nonfinite quantity")
    return result


def audit_discrepancies(products, stores, stock, approved_pairs, organization_id, *, standalone_ids=()):
    """Compare same-store balances for manually verified ID pairs.

    Missing main balances are unknown, not zero. Positive parallel balances
    are reported separately and never added to the main balance. The raw
    source balances remain visible; no data is modified.
    """
    index = _products(products)
    active = {s["id"] for s in stores if s.get("id") and not s.get("deleted")}
    pairs = dict(approved_pairs)
    standalone_ids = set(standalone_ids)
    if standalone_ids & set(pairs):
        raise ValueError("SKU cannot be standalone and linked")
    if set(pairs) & set(pairs.values()):
        raise ValueError("Chained or self-linked SKU mapping")
    for parallel, main in pairs.items():
        if parallel not in index or main not in index:
            raise ValueError("Mapping contains missing or inactive product")
        # Explicit owner-approved IDs need not contain the literal BШ suffix.
        if (_parallel_name(index[main].get("name")) is not None
                or index[parallel].get("type") == "OUTER"
                or index[main].get("type") == "OUTER"
                or not _same_unit(index[parallel], index[main])):
            raise ValueError("Mapping requires non-OUTER cards and equal units")
    balances = {}
    for row in stock:
        if row.get("organizationId") != organization_id:
            raise ValueError("Stock belongs to a different organization")
        store, product = row.get("storeId"), row.get("productId")
        if store not in active:
            continue
        key = (store, product)
        if key in balances:
            raise ValueError("Duplicate stock row")
        balances[key] = _quantity(row.get("quantity"))
    result = []
    grouped = {}
    for (store, pid), qty in balances.items():
        if pid not in index or (pid not in pairs and _parallel_name(index[pid].get("name")) is None):
            continue
        if qty == 0:
            continue
        if pid in standalone_ids:
            result.append({"store_id": store, "parallel_id": pid,
                           "parallel_quantity": str(qty),
                           "status": ("negative_standalone_review" if qty < 0
                                      else "standalone_accounting_position"),
                           "available_for_sale": None})
            continue
        main = pairs.get(pid)
        if main is None:
            result.append({"store_id": store, "parallel_id": pid,
                           "parallel_quantity": str(qty),
                           "status": "unmapped_discrepancy"})
            continue
        grouped.setdefault((store, main), []).append((pid, qty))
    for (store, main), aliases in sorted(grouped.items()):
        raw = balances.get((store, main))
        negatives = sum((q for _, q in aliases if q < 0), Decimal(0))
        positive = any(q > 0 for _, q in aliases)
        estimate = raw + negatives if raw is not None and not positive else None
        result.append({
            "store_id": store, "main_id": main,
            "main_quantity": str(raw) if raw is not None else None,
            "parallel_balances": [{"product_id": pid, "quantity": str(q)}
                                  for pid, q in sorted(aliases)],
            "negative_discrepancy": str(negatives),
            "unverified_physical_estimate": str(estimate) if estimate is not None else None,
            "status": "physical_count_and_accounting_review_required",
            "available_for_sale": None,
        })
    return result
