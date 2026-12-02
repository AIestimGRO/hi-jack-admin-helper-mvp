from datetime import datetime, timedelta, timezone

import pytest

from ops_agent.iiko_feeds import collect_feed, SALES_GROUP, SALES_SUM
from ops_agent.iiko_discrepancies import candidate_pairs, audit_discrepancies
from ops_agent.iiko_scheduler import SCHEDULE, latest_slot

AT = datetime(2026, 12, 2, 9, tzinfo=timezone.utc)


class Client:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def read(self, path, payload):
        self.calls.append((path, payload))
        return self.response


def test_sales_window_and_org():
    row = {k: "x" for k in SALES_GROUP}
    row.update({k: 1 for k in SALES_SUM})
    client = Client({"data": [dict(row, CardOwner="private")]})
    result = collect_feed(client, "org", "sales", AT)
    assert result["sales"] == [row]
    assert result["window"] == [{"from": "2026-11-25", "to": "2026-12-02"}]
    assert client.calls[0][1]["filters"][1]["values"] == ["org"]


def test_invalid_sales_rejected():
    with pytest.raises(ValueError):
        collect_feed(Client({"data": [{}]}), "org", "sales", AT)


def test_invoice_details_minimized():
    client = Client([{"documentId": "d", "sum": 100, "comment": "private",
                      "counteragent": {"id": "supplier", "phone": "private"},
                      "items": [{"productId": "p", "amount": 2, "price": 50,
                                 "comment": "private"}]}])
    result = collect_feed(client, "org", "invoices", AT)["invoices"][0]
    assert result["counteragent"] == {"id": "supplier"}
    assert "comment" not in result
    assert "comment" not in result["items"][0]
    assert result["items"][0]["price"] == 50
    assert client.calls[0][1]["returnFullDetails"] is True


def test_missing_invoice_details_rejected():
    with pytest.raises(ValueError):
        collect_feed(Client([{"documentId": "d"}]), "org", "invoices", AT)


def test_duplicate_writeoff_rejected():
    with pytest.raises(ValueError):
        collect_feed(Client([{"documentId": "d"}] * 2), "org", "writeoffs", AT)


@pytest.mark.parametrize("job", ["stock", "sales", "invoices", "writeoffs"])
def test_new_schedules(job):
    assert SCHEDULE[job] == (3, 15)
    morning = AT.replace(hour=0)  # 03:00 MSK
    evening = morning + timedelta(hours=12)  # 15:00 MSK
    assert latest_slot(job, AT) == morning
    assert latest_slot(job, morning) == morning
    assert latest_slot(job, evening - timedelta(seconds=1)) == morning
    assert latest_slot(job, evening) == evening
    assert latest_slot(job, morning - timedelta(seconds=1)) == morning - timedelta(hours=12)


def test_standalone_and_new_candidate():
    p = {"productId": "p", "name": "Напиток БШ", "amountUnitId": "u"}
    assert candidate_pairs([p], standalone_ids={"p"})[0]["status"] == "standalone"
    main = dict(p, productId="m", name="Напиток")
    assert candidate_pairs([p, main], standalone_ids={"p"})[0]["status"] == "review_required"
    stock = [{"organizationId": "org", "storeId": "s", "productId": "p", "quantity": 5}]
    result = audit_discrepancies([p], [{"id": "s"}], stock, {}, "org", standalone_ids={"p"})
    assert result[0]["status"] == "standalone_accounting_position"
    stock[0]["quantity"] = -2
    result = audit_discrepancies([p], [{"id": "s"}], stock, {}, "org", standalone_ids={"p"})
    assert result[0]["status"] == "negative_standalone_review"
