from contextlib import closing
from datetime import datetime, timezone
from types import SimpleNamespace
import sqlite3

import pytest

from ops_agent.jackside import (
    BASE, SCOPES, JacksideClient, JacksideDesk, JacksideError, meta, open_cache, rows, sync,
)

STAMP = datetime(2026, 12, 2, 10, tzinfo=timezone.utc)
AT = STAMP.isoformat()


class Fake:
    def __init__(self):
        self.data = {
            "catalog": [{"id": 1, "title": "Cola", "price_jc": 50, "is_active": 1}],
            "cards": [{"id": 1, "client_id": 2, "nickname": "Player", "reward_title": "Cola",
                       "price_paid_jc": 50, "source_type": "purchase", "status": "active",
                       "created_at": AT}],
            "events": [{"id": 1, "card_id": 1, "action": "purchase_issued", "created_at": AT}],
            "ledger": [{"id": 1, "amount": -50, "operation_type": "vault_purchase", "created_at": AT}],
        }
        self.calls = []
        self.failure = None

    def get(self, path):
        return {"scopes": list(SCOPES)}

    def pages(self, kind, after):
        self.calls.append((kind, after))
        if self.failure == kind:
            raise JacksideError("offline")
        return [r for r in self.data[kind] if r["id"] > after]


def test_atomic_incremental_sync(tmp_path):
    path = tmp_path / "cache.sqlite3"
    client = Fake()
    assert sync(client, path, STAMP) == dict.fromkeys(client.data, 1)
    client.data["cards"][0]["status"] = "redeemed"
    client.data["events"].append({"id": 2, "card_id": 1, "action": "activation_timeout_redeemed", "created_at": AT})
    client.failure = "ledger"
    with pytest.raises(JacksideError):
        sync(client, path, STAMP)
    with closing(open_cache(path)) as db:
        assert rows(db, "cards")[0]["status"] == "active"
        assert meta(db, "events_cursor") == "1"
    client.failure = None
    assert sync(client, path, STAMP)["events"] == 2
    assert ("events", 1) in client.calls
    assert sync(client, path, STAMP)["events"] == 2
    with closing(open_cache(path)) as db:
        assert rows(db, "cards")[0]["status"] == "redeemed"
        assert meta(db, "events_cursor") == "2"
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM js_rows")


def test_owner_reports(tmp_path, monkeypatch):
    path = tmp_path / "cache.sqlite3"
    monkeypatch.setenv("HJOPS_JACKSIDE_CACHE", str(path))
    monkeypatch.setenv("HJOPS_JACKSIDE_ENABLED", "true")
    desk = JacksideDesk(None, None)
    assert "недоступны" in desk.command("/jackside", STAMP)
    sync(Fake(), path, STAMP)
    assert "Списано: 50 JC" in desk.command("/jackside", STAMP)
    assert "Player" in desk.command("/jackside_player Player", STAMP)
    assert "Player" in desk.command("джек, покажи покупки за джеккоины", STAMP)
    assert "устаревшими" in desk.command("/jackside", STAMP.replace(hour=11))
    assert desk.command("/unrelated", STAMP) is None
    monkeypatch.setenv("HJOPS_JACKSIDE_ENABLED", "false")
    assert "выключена" in JacksideDesk(None, None).command("/jackside", STAMP)


def test_pagination_fail_closed(monkeypatch):
    client = JacksideClient("x" * 64, BASE)
    monkeypatch.setattr(client, "get", lambda path: {"items": [{"id": 1}], "has_more": True, "next_cursor": 1})
    with pytest.raises(JacksideError, match="non-increasing"):
        client.pages("events")
    with pytest.raises(JacksideError):
        JacksideClient("x" * 64, "https://example.com")
