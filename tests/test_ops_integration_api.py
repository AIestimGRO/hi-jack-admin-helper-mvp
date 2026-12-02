from pathlib import Path
import sqlite3

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.ops_integration_api import PREFIX, READ_SCOPES, install_ops_api


@pytest.fixture
def integration(tmp_path, monkeypatch):
    path = tmp_path / "source.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
        CREATE TABLE clients(id INTEGER PRIMARY KEY, nickname TEXT, phone_local TEXT);
        CREATE TABLE vault_catalog_rewards(id INTEGER PRIMARY KEY, code TEXT, title TEXT,
          category TEXT, price_jc INTEGER, validity_days INTEGER, inventory_total INTEGER,
          is_active INTEGER, updated_at TEXT);
        CREATE TABLE vault_member_rewards(id INTEGER PRIMARY KEY, client_id INTEGER,
          catalog_reward_id INTEGER, source_type TEXT, price_paid_jc INTEGER, status TEXT,
          created_at TEXT, valid_from TEXT, valid_until TEXT, activated_at TEXT,
          activation_expires_at TEXT, redeemed_at TEXT, redeemed_by_admin_id INTEGER,
          cancelled_at TEXT, cancelled_by_admin_id INTEGER, code TEXT, activation_code TEXT);
        CREATE TABLE vault_reward_events(id INTEGER PRIMARY KEY, member_reward_id INTEGER,
          catalog_reward_id INTEGER, client_id INTEGER, action TEXT, admin_id INTEGER,
          created_at TEXT, details TEXT, code TEXT);
        CREATE TABLE jackcoin_ledger(id INTEGER PRIMARY KEY, client_id INTEGER, amount INTEGER,
          operation_type TEXT, source_type TEXT, source_id TEXT, created_by_admin_id INTEGER,
          created_at TEXT, comment TEXT);
        INSERT INTO clients VALUES(1,'Player','secret-phone');
        INSERT INTO vault_catalog_rewards VALUES(1,'cola','Cola','drink',50,30,10,1,'2026-12-01 10:00:00');
        INSERT INTO vault_member_rewards VALUES
          (1,1,1,'purchase',50,'redeemed','2026-12-01 10:00:00','2026-12-01 10:00:00',
           NULL,'2026-12-01T10:01:00+00:00','2026-12-01T10:16:00+00:00',
           '2026-12-01T10:16:00+00:00',NULL,NULL,NULL,'secret-card','1234'),
          (2,1,1,'final_prize',0,'redeemed','2026-12-01 11:00:00','2026-12-01 11:00:00',
           NULL,NULL,NULL,'2026-12-01 12:00:00',3,NULL,NULL,'secret-prize',NULL),
          (3,1,1,'purchase',50,'cancelled','2026-12-01 13:00:00','2026-12-01 13:00:00',
           NULL,NULL,NULL,NULL,NULL,'2026-12-01 14:00:00',3,'secret-cancel',NULL);
        INSERT INTO vault_reward_events VALUES
          (1,1,1,1,'purchase_issued',NULL,'2026-12-01 10:00:00','secret-details','secret-card'),
          (2,1,1,1,'activation_timeout_redeemed',NULL,'2026-12-01 10:16:00','{}','secret-card'),
          (3,2,1,1,'redeemed',3,'2026-12-01 12:00:00','{}','secret-prize'),
          (4,3,1,1,'cancelled',3,'2026-12-01 14:00:00','{}','secret-cancel');
        INSERT INTO jackcoin_ledger VALUES
          (1,1,-50,'vault_purchase','vault_reward','1',NULL,'2026-12-01 10:00:00','secret'),
          (2,1,50,'vault_refund','vault_reward','3',3,'2026-12-01 14:00:00','secret'),
          (3,1,10,'quiz','quiz','1',NULL,'2026-12-01 14:00:00','secret');
        """)
    from types import SimpleNamespace
    app = FastAPI()
    app.state.settings = SimpleNamespace(db_path=path)
    legacy_calls = []

    @app.middleware("http")
    async def legacy(request: Request, call_next):
        legacy_calls.append(request.url.path)
        return await call_next(request)

    @app.get("/normal")
    def normal():
        return {"ok": True}

    install_ops_api(app)
    token = "test-token-" + "x" * 40
    monkeypatch.setenv("HJC_OPS_API_ENABLED", "true")
    monkeypatch.setenv("HJC_OPS_API_TOKEN", token)
    monkeypatch.setenv("HJC_OPS_API_HOSTS", "testserver")
    monkeypatch.setenv("HJC_OPS_API_SCOPES", ",".join(sorted(READ_SCOPES)))
    with TestClient(app) as client:
        yield client, {"Authorization": "Bearer " + token}, path, legacy_calls


def test_access_and_future_scopes(integration, monkeypatch):
    client, headers, _, legacy = integration
    assert client.get(PREFIX + "/health").status_code == 401
    assert client.get(PREFIX + "/health", headers=headers).status_code == 200
    assert client.get(PREFIX + "/health", headers={**headers, "Host": "club.hijackpoker.ru"}).status_code == 404
    monkeypatch.setenv("HJC_OPS_API_SCOPES", "quiz.publish,vault.catalog.read")
    caps = client.get(PREFIX + "/capabilities", headers=headers).json()
    assert caps["scopes"] == ["vault.catalog.read"]
    assert caps["quiz_write_enabled"] is False
    assert "quiz.publish" in caps["reserved_scopes"]
    assert client.get(PREFIX + "/vault/cards", headers=headers).status_code == 403
    assert client.post(PREFIX + "/quiz/publish", headers=headers).status_code == 404
    monkeypatch.setenv("HJC_OPS_API_ENABLED", "false")
    assert client.get(PREFIX + "/health", headers=headers).status_code == 404
    assert not legacy
    assert client.get("/normal").status_code == 200
    assert legacy == ["/normal"]


def test_vault_readonly_and_safe_fields(integration):
    client, headers, path, legacy = integration
    before = Path(path).read_bytes()
    catalog = client.get(PREFIX + "/vault/catalog", headers=headers)
    assert catalog.json()["items"][0]["inventory_used"] == 2
    cards = client.get(PREFIX + "/vault/cards", headers=headers)
    items = cards.json()["items"]
    assert items[0]["redemption_event"] == "activation_timeout_redeemed"
    assert items[1]["source_type"] == "final_prize"
    assert items[1]["redemption_event"] == "redeemed"
    assert items[2]["status"] == "cancelled"
    assert items[0]["created_at"].endswith("+00:00")
    assert cards.headers["Cache-Control"] == "no-store"
    ledger = client.get(PREFIX + "/vault/ledger", headers=headers)
    assert [r["amount"] for r in ledger.json()["items"]] == [-50, 50]
    for response in (cards, ledger, catalog):
        assert "secret" not in response.text
        assert "activation_code" not in response.text
        assert "phone_local" not in response.text
    assert Path(path).read_bytes() == before
    assert not legacy


def test_event_cursor_and_period(integration):
    client, headers, _, _ = integration
    first = client.get(PREFIX + "/vault/events", headers=headers, params={"limit": 2}).json()
    assert first["has_more"]
    assert [e["id"] for e in first["items"]] == [1, 2]
    second = client.get(PREFIX + "/vault/events", headers=headers,
                        params={"after_id": first["next_cursor"]}).json()
    assert [e["id"] for e in second["items"]] == [3, 4]
    assert not second["has_more"]
    assert client.get(PREFIX + "/vault/events", headers=headers,
                      params={"since": "2026-12-01T10:00:00"}).status_code == 422
    filtered = client.get(PREFIX + "/vault/events", headers=headers,
                          params={"since": "2026-12-01T13:00:00+03:00",
                                  "until": "2026-12-01T13:16:00+03:00"}).json()
    assert [e["id"] for e in filtered["items"]] == [1]


def test_reconciliation_scope_closed_only_and_fingerprint(integration, monkeypatch):
    import hmac
    client, headers, path, legacy = integration
    with sqlite3.connect(path) as conn:
        conn.execute("""
            INSERT INTO vault_member_rewards
            SELECT 4,client_id,catalog_reward_id,source_type,price_paid_jc,
                   'active',created_at,valid_from,valid_until,activated_at,
                   activation_expires_at,NULL,NULL,NULL,NULL,'active-secret','0123'
            FROM vault_member_rewards WHERE id=1
        """)
        conn.execute("UPDATE vault_member_rewards SET activation_code='0123' WHERE id=1")
    before = path.read_bytes()
    url = PREFIX + "/vault/reconciliation"
    token = headers["Authorization"].removeprefix("Bearer ")
    key = hmac.digest(token.encode(), b"jackside/reconciliation/key/v1", "sha256")
    expected = hmac.digest(key, b"card:1:0123", "sha256").hex()
    monkeypatch.setenv("HJC_OPS_API_SCOPES", "vault.cards.read")
    assert client.get(url, headers=headers).status_code == 403
    monkeypatch.setenv("HJC_OPS_API_SCOPES", "vault.reconciliation.read")
    assert client.get(url).status_code == 401
    assert client.get(url, headers=headers).status_code == 200
    response = client.get(url, headers=headers)
    rows = response.json()["items"]
    assert [r["id"] for r in rows] == [1, 2, 3]
    assert rows[0]["code_fingerprint"] == expected
    assert rows[1]["code_fingerprint"] is None
    assert rows[2]["code_fingerprint"] is None
    assert all("activation_code" not in r and "code" not in r for r in rows)
    assert "secret" not in response.text
    assert response.headers["Cache-Control"] == "no-store"
    first = client.get(url, headers=headers, params={"limit": 1}).json()
    assert first["has_more"]
    assert first["next_cursor"] == 1
    assert [r["id"] for r in client.get(url, headers=headers,
        params={"after_id": 1}).json()["items"]] == [2, 3]
    assert client.get(url, headers=headers, params={"since": "2026-12-01T10:00:00"}).status_code == 422
    assert [r["id"] for r in client.get(url, headers=headers,
        params={"since": "2026-12-01T10:00:00+00:00",
                "until": "2026-12-01T10:02:00+00:00"}).json()["items"]] == [1]
    assert client.get(PREFIX + "/vault/cards", headers=headers).status_code == 403
    assert path.read_bytes() == before
    assert not legacy
