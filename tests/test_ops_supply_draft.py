import pytest

from ops_agent.supply_draft import build_document_plan


def forecast():
    return {
        "mode": "planning_only",
        "order_submission": False,
        "date": "2026-12-14",
        "items_truncated": False,
        "items": [
            {
                "planning_status": "recommended",
                "product_id": "water-01",
                "name": "Вода",
                "unit": "шт",
                "balance": "3",
                "suggested_qty": 12,
                "supplier": "opttrade",
                "historical_unit_price": "90.00",
                "price_date": "2026-12-13",
                "reasons": [],
            },
            {
                "planning_status": "recommended",
                "product_id": "tea-02",
                "name": "Чай",
                "unit": "уп",
                "balance": "1",
                "suggested_qty": 2,
                "supplier": "opttrade",
                "historical_unit_price": "100.00",
                "price_date": "2026-12-13",
                "reasons": [],
            },
            {
                "planning_status": "blocked",
                "product_id": "milk-03",
                "name": "Молоко",
                "unit": "шт",
                "balance": None,
                "suggested_qty": None,
                "supplier": None,
                "historical_unit_price": None,
                "price_date": None,
                "reasons": ["поставщик не подтверждён", "неполная история продаж"],
            },
        ],
        "baskets": [
            {
                "supplier": "opttrade",
                "name": "Опттрейд",
                "status": "draft_only",
                "minimum_rub": "5000",
                "reasons": [],
                "lines_truncated": False,
            },
        ],
        "suppliers": {
            "opttrade": {"name": "Опттрейд", "minimum_rub": "5000", "expected_delivery_days": 1},
        },
        "coverage": {"7": 7, "30": 30, "90": 90},
        "horizon_days": 8,
        "calendar_available": False,
        "stock_at": "2026-12-14T10:00:00+00:00",
        "catalog_at": "2026-12-14T09:00:00+00:00",
        "method": "Прямые продажи товаров за закрытые дни.",
        "off_ledger_items": {},
    }


def test_procurement_draft_uses_only_recommended_rows_and_never_pads_minimum():
    plan, meta = build_document_plan(forecast())

    assert meta == {
        "supplier_count": 1,
        "line_count": 2,
        "blocked_product_count": 1,
        "supplier_check_count": 1,
        "review_count": 2,
        "estimated_total": "1280,00",
    }
    summary = plan["tables"][0]["rows"]
    assert summary[1][0] == "Опттрейд"
    assert summary[1][1] == 2
    assert summary[1][2] == "1280,00"
    assert "ниже минимальной суммы" in summary[1][4]

    supplier_rows = next(t["rows"] for t in plan["tables"] if t["name"] == "Опттрейд")
    assert supplier_rows[1][1:4] == ["Вода", 12, "шт"]
    assert supplier_rows[2][1:4] == ["Чай", 2, "уп"]
    assert sum(row[2] for row in supplier_rows[1:]) == 14
    assert all(row[1] != "Молоко" for row in supplier_rows[1:])

    blocked_rows = next(t["rows"] for t in plan["tables"] if t["name"] == "Требует проверки")
    assert any(row[1] == "Молоко" and "поставщик не подтверждён" in row[4] for row in blocked_rows[1:])
    assert any("ниже минимальной суммы" in row[4] for row in blocked_rows[1:])
    assert any("не отправлена поставщику" in p for s in plan["sections"] for p in s["paragraphs"])
    assert any("без турнирной поправки" in p for s in plan["sections"] for p in s["paragraphs"])


def test_procurement_draft_marks_unknown_price_instead_of_inventing_total():
    data = forecast()
    data["items"][1]["historical_unit_price"] = None
    data["items"][1]["price_date"] = None
    plan, meta = build_document_plan(data)
    summary = plan["tables"][0]["rows"][1]
    assert summary[2] == "н/д"
    assert "нет сопоставимой исторической цены" in summary[4]
    assert meta["estimated_total"] == "н/д"


def test_procurement_draft_rejects_truncated_or_ambiguous_source():
    data = forecast()
    data["items_truncated"] = True
    with pytest.raises(ValueError, match="truncated"):
        build_document_plan(data)

    data = forecast()
    data["items"][0]["supplier"] = "unknown"
    with pytest.raises(ValueError, match="confirmed supplier"):
        build_document_plan(data)


def test_procurement_draft_rejects_duplicate_rows_and_invalid_quantities():
    data = forecast()
    data["items"][1]["product_id"] = "water-01"
    with pytest.raises(ValueError, match="duplicate recommended product"):
        build_document_plan(data)

    data = forecast()
    data["items"][0]["suggested_qty"] = 0
    with pytest.raises(ValueError, match="positive integer quantity"):
        build_document_plan(data)


def test_procurement_draft_never_claims_tournament_adjustment_without_calendar():
    data = forecast()
    plan, _ = build_document_plan(data)
    text = " ".join(p for section in plan["sections"] for p in section["paragraphs"])
    assert "Фильтр по поставщику/товару не задан" in text
    assert "календарная поправка" in text.lower()
    assert "недоступна; прогноз без турнирной поправки" in text
