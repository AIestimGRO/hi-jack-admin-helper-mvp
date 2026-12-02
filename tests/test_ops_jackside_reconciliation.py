import hmac
import json

import pytest

from ops_agent.jackside_reconciliation import probe, closed_cards, fetch_items, GROUPS, SUMS
from ops_agent.jackside import JacksideError

TOKEN = "x" * 40


def card(i, code, day="25"):
    key = hmac.digest(TOKEN.encode(), b"jackside/reconciliation/key/v1", "sha256")
    return {"id": i, "catalog_reward_id": 2, "status": "redeemed",
            "activated_at": f"2026-11-{day}T17:20:00+00:00",
            "activation_expires_at": f"2026-11-{day}T17:35:00+00:00",
            "code_fingerprint": hmac.digest(key, f"card:{i}:{code}".encode(), "sha256").hex()}


def item(**overrides):
    return {"Comment": "0123", "DishServicePrintTime": "2026-11-25T20:26:08.366",
            "OpenDate.Typed": "2026-11-26", "DishName": "Cola", "DishId": "p",
            "DishSumInt": 300, "DishDiscountSumInt": 0, "DishAmountInt": 1,
            "DishReturnSum": 0, "DiscountPercent": 1, "Storned": "FALSE",
            "OrderDeleted": "NOT_DELETED", "DeletedWithWriteoff": "NOT_DELETED", **overrides}


def test_reused_code_time_and_leading_zero():
    cards = [card(1, "0123"), card(2, "0123", "26")]
    data = probe([item()], cards, [{"id": 2, "title": "Cola"}], TOKEN)
    r = data["candidates"][0]
    assert r["result"] == "unique_time_candidate"
    assert r["card_ids"] == [1]
    assert r["clean_status"] and r["full_discount"] and r["quantity_one"]
    assert "0123" not in json.dumps(data)
    assert cards[0]["code_fingerprint"] not in json.dumps(data)


def test_ambiguous_and_deleted_and_duplicates():
    rows = [item(), item(OrderDeleted="DELETED", DiscountPercent=0),
            item(Comment="unrelated private text")]
    out = probe(rows, [card(1, "0123")], [], TOKEN)
    assert out["stats"]["cards_with_repeated_candidate"] == 1
    assert not out["candidates"][1]["clean_status"]
    assert not out["candidates"][1]["full_discount"]
    assert "private text" not in json.dumps(out)
    assert probe([item()], [card(1, "0123"), card(2, "0123")], [], TOKEN)["candidates"][0]["result"] == "ambiguous_time_candidates"
    assert probe([item(DishServicePrintTime=None)], [card(1, "0123")], [], TOKEN)["candidates"][0]["result"] == "code_only_review"


def test_invalid_sources_fail_closed():
    class JS:
        def get(self, path):
            if path == "/capabilities":
                return {"scopes": ["vault.reconciliation.read"]}
            return {"items": [dict(card(1, "0123"), status="active")],
                    "has_more": False, "next_cursor": 1}
    with pytest.raises(JacksideError):
        closed_cards(JS())
    class IIKO:
        def read(self, path, payload):
            row = {k: None for k in GROUPS + SUMS}
            row["ItemSaleEvent.Id"] = "same"
            return {"data": [row, row]}
    from datetime import date
    with pytest.raises(ValueError):
        fetch_items(IIKO(), "org", date(2026, 11, 25), date(2026, 12, 2))
