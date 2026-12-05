import pytest

from ops_agent.iiko_discrepancies import audit_discrepancies, candidate_pairs

ORG = "org"
PRODUCTS = [
    {"productId": "main", "name": "Hoegaarden 0.5", "amountUnitId": "bottle"},
    {"productId": "alias", "name": "БШ Hoegaarden 0.5", "amountUnitId": "bottle"},
    {"productId": "other", "name": "Hoegaarden 0.33", "amountUnitId": "bottle"},
]
STORES = [{"id": "bar"}, {"id": "warehouse"}, {"id": "deleted", "deleted": True}]


def row(pid, quantity, store="bar"):
    return {"organizationId": ORG, "storeId": store, "productId": pid, "quantity": quantity}


def audit(rows, pairs=None, products=PRODUCTS):
    return audit_discrepancies(products, STORES, rows,
                               {"alias": "main"} if pairs is None else pairs, ORG)


def test_candidates_are_not_automatically_approved():
    assert candidate_pairs(PRODUCTS) == [
        {"parallel_id": "alias", "candidate_ids": ["main"], "status": "review_required"}]
    result = audit([row("main", 40), row("alias", -15)], {})
    assert result[0]["status"] == "unmapped_discrepancy"
    assert "unverified_physical_estimate" not in result[0]


def test_discrepancy_preserves_raw_balances():
    result = audit([row("main", 40), row("alias", -15)])[0]
    assert result["main_quantity"] == "40"
    assert result["negative_discrepancy"] == "-15"
    assert result["unverified_physical_estimate"] == "25"
    assert result["available_for_sale"] is None
    assert result["status"] == "physical_count_and_accounting_review_required"


def test_no_cross_warehouse_inference():
    result = audit([row("main", 40, "warehouse"), row("alias", -15)])[0]
    assert result["main_quantity"] is None
    assert result["unverified_physical_estimate"] is None


def test_positive_alias_requires_review_not_addition():
    result = audit([row("main", 40), row("alias", 15)])[0]
    assert result["unverified_physical_estimate"] is None


def test_negative_estimate_not_hidden():
    assert audit([row("main", 3), row("alias", -5)])[0]["unverified_physical_estimate"] == "-2"


def test_unit_mismatch_rejected():
    products = [dict(p) for p in PRODUCTS]
    products[1]["amountUnitId"] = "litre"
    assert candidate_pairs(products)[0]["candidate_ids"] == []
    with pytest.raises(ValueError):
        audit([row("main", 40), row("alias", -15)], products=products)


def test_ambiguous_names_remain_candidates_only():
    products = PRODUCTS + [dict(PRODUCTS[0], productId="duplicate-name")]
    assert candidate_pairs(products)[0]["candidate_ids"] == ["duplicate-name", "main"]


def test_deleted_warehouse_excluded():
    assert audit([row("main", 40, "deleted"), row("alias", -15, "deleted")]) == []


def test_duplicate_stock_rejected():
    with pytest.raises(ValueError):
        audit([row("main", 40), row("alias", -15), row("alias", -15)])


@pytest.mark.parametrize("label", ["напитокбш", "напиток без штрихкода", "без штрихкода напиток"])
def test_extended_labels_are_review_candidates(label):
    products = [
        {"productId": "p", "name": label, "amountUnitId": "bottle", "type": "GOODS"},
        {"productId": "m", "name": "напиток", "amountUnitId": "bottle", "type": "GOODS"},
        {"productId": "external", "name": "напиток", "amountUnitId": "bottle", "type": "OUTER"},
    ]
    assert candidate_pairs(products) == [
        {"parallel_id": "p", "candidate_ids": ["m"], "status": "review_required"}
    ]
    with pytest.raises(ValueError):
        audit([], {"p": "external"}, products=products)


def test_explicit_alias_without_suffix_requires_id_approval():
    products=[dict(PRODUCTS[0],name="Leffe Blond"),dict(PRODUCTS[1],name="Leffe"),PRODUCTS[2]]
    assert candidate_pairs(products)==[]
    rows=[row("main",19),row("alias",-3)]
    assert audit(rows,{},products)==[]
    result=audit(rows,{"alias":"main"},products)[0]
    assert result["main_quantity"]=="19"
    assert result["parallel_balances"]==[{"product_id":"alias","quantity":"-3"}]
    assert result["unverified_physical_estimate"]=="16"
    bad=[products[0],dict(products[1],amountUnitId="litre"),products[2]]
    with pytest.raises(ValueError):
        audit(rows,{"alias":"main"},bad)
