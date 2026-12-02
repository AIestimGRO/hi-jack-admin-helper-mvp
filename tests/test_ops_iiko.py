import json
from datetime import datetime, timezone

import pytest

from ops_agent.iiko import AUTH, IikoClient, IikoError, load_credentials

CREDENTIALS = {"appId": "test-app", "clientSecret": "test-secret", "apiKey": "test-key"}
PRODUCTS = "/api/nomenclature/v2/product/list"
STOCK = "/api/inventory/v1/stock_balance/list"


def test_rejects_write_before_transport():
    def forbidden(*args):
        pytest.fail("Network must not be used")
    client = IikoClient(CREDENTIALS, transport=forbidden)
    with pytest.raises(ValueError):
        client.read("/api/inventory/v1/incoming_invoice/create", {})
    with pytest.raises(ValueError):
        client.read(AUTH, {})


def test_pagination_and_token_reuse():
    calls = []
    def transport(path, payload, token):
        calls.append((path, payload, token))
        if path == AUTH:
            return {"token": "fake"}
        assert token == "fake"
        offset = payload["offset"]
        return {"items": [{"productId": str(offset)}], "offset": offset, "totalCount": 2}
    client = IikoClient(CREDENTIALS, transport=transport, min_interval=0)
    assert client.products() == [{"productId": "0"}, {"productId": "1"}]
    assert [c[0] for c in calls] == [AUTH, PRODUCTS, PRODUCTS]
    assert calls[-1][1]["offset"] == 1


@pytest.mark.parametrize("second", [
    {"items": [], "totalCount": 2},
    {"items": [{}], "totalCount": 3},
    {"items": [{}], "offset": 0, "totalCount": 2},
])
def test_partial_pagination_fails(second):
    def transport(path, payload, token):
        if path == AUTH:
            return {"token": "fake"}
        if payload["offset"] == 0:
            return {"items": [{}], "totalCount": 2}
        return second
    client = IikoClient(CREDENTIALS, transport=transport, min_interval=0)
    with pytest.raises(IikoError):
        client.products()


def test_refresh_only_once_on_401():
    calls = []
    def transport(path, payload, token):
        calls.append(path)
        if path == AUTH:
            return {"token": "fake"}
        raise IikoError(path, 401)
    client = IikoClient(CREDENTIALS, transport=transport, min_interval=0)
    with pytest.raises(IikoError):
        client.read(PRODUCTS, {})
    assert calls == [AUTH, PRODUCTS, AUTH, PRODUCTS]


def test_rate_limit_is_not_retried():
    calls = []
    def transport(path, payload, token):
        calls.append(path)
        if path == AUTH:
            return {"token": "fake"}
        raise IikoError(path, 429)
    client = IikoClient(CREDENTIALS, transport=transport, min_interval=0)
    with pytest.raises(IikoError) as error:
        client.products()
    assert error.value.status == 429
    assert calls == [AUTH, PRODUCTS]


def test_stock_moscow_time():
    def transport(path, payload, token):
        if path == AUTH:
            return {"token": "fake"}
        assert path == STOCK
        assert payload["balanceAt"] == "2026-12-02T03:00:00"
        assert payload["organizationId"] == "test-org"
        return {"items": [], "totalCount": 0}
    client = IikoClient(CREDENTIALS, transport=transport, min_interval=0)
    assert client.stock("test-org", datetime(2026, 12, 2, tzinfo=timezone.utc)) == []
    with pytest.raises(ValueError):
        client.stock("test-org", datetime(2026, 12, 2))


def test_credentials_private_file(tmp_path):
    path = tmp_path / "iiko.json"
    path.write_text(json.dumps(CREDENTIALS))
    path.chmod(0o600)
    assert load_credentials(path) == CREDENTIALS
    path.chmod(0o644)
    with pytest.raises(ValueError):
        load_credentials(path)


def test_credentials_symlink_rejected(tmp_path):
    path = tmp_path / "iiko.json"
    path.write_text(json.dumps(CREDENTIALS))
    path.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(OSError):
        load_credentials(link)
