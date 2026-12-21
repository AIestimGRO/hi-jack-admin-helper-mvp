"""Private read path. All messages and bindings below exist only in disposable SQLite."""

import json
from unittest.mock import Mock, patch

import pytest

from ops_agent import bot
from ops_agent.core import OperationsAgent, Settings, Store
from ops_agent.foundation_health import pulse
from ops_agent.owner_core import OwnerCore, VerifiedIdentity, identity_hash


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setenv("HJOPS_OWNER_CONTROL_ENABLED", "true")
    monkeypatch.setenv("HJOPS_AGENT_ENABLED", "true")
    s = Settings(
        456,
        frozenset({-100}),
        sending_enabled=True,
        database_path=tmp_path / "test.sqlite",
    )
    store = Store(s.database_path)
    a = OperationsAgent(s, store)
    OwnerCore(s, store, lambda _: None)
    pulse(store.conn, "agent_runtime", "idle")
    try:
        yield a
    finally:
        store.conn.close()


def bind(a, *scopes, channel="telegram", actor=456):
    ident = VerifiedIdentity("https://api.telegram.org", str(actor), channel)
    with a.store.conn:
        a.store.conn.execute(
            "INSERT INTO owner_adapter_bindings(identity_hash,channel,owner_id,scopes,active,version) VALUES(?,?,?,?,1,1)",
            (identity_hash(ident), channel, actor, json.dumps(scopes)),
        )


def request(a, text, n=77, sender=456, chat=456, kind="private", **attrs):
    a.process(
        {
            "update_id": n,
            "message": {
                "message_id": n,
                "from": {"id": sender, "is_bot": False},
                "chat": {"id": chat, "type": kind},
                "text": text,
                **attrs,
            },
        }
    )


def responses(a):
    return [
        dict(r)
        for r in a.store.conn.execute(
            "SELECT * FROM outgoing WHERE event_key LIKE 'owner-read:%' ORDER BY id"
        )
    ]


def test_no_auto_binding(agent):
    bind(agent, "club:read", channel="chatgpt")
    request(agent, "/jack участники турнира 12")
    assert "привязк" in responses(agent)[0]["text"].lower()
    assert not agent.store.conn.execute(
        "SELECT id FROM owner_adapter_bindings WHERE channel='telegram'"
    ).fetchone()


def test_roster_async_retry_and_delivery(agent):
    from ops_agent import owner_telegram_reads as reads

    bind(agent, "club:read")
    reader = Mock()
    source = {
        "/users/": [dict(id=1, nickname="Example", phone="9990000001", is_active=True)],
        "/tournaments/": [
            dict(id=12, title="Demo", started_at="2026-03-08T19:00:00+03:00")
        ],
        "/tournaments/12/participants/": [
            dict(id=5, tournament_id=12, user_id=1, status="REGISTERED", table_number=2)
        ],
    }
    reader.pages.side_effect = lambda path: [dict(x) for x in source[path]]
    with patch("ops_agent.agent_tools.DomainTools.read_client", return_value=reader):
        for _ in range(2):
            request(agent, "Джек, покажи участников турнира №12")
        reader.pages.assert_not_called()
        assert reads.run_one(agent.settings, agent.store)
        assert not reads.run_one(agent.settings, agent.store)
    assert len(responses(agent)) == 1
    assert "Example" in responses(agent)[0]["text"]
    assert "9990000001" in responses(agent)[0]["text"]
    assert not agent.store.conn.execute("SELECT 1 FROM agent_missions").fetchone()
    api = Mock()
    api.call.return_value = {"message_id": 1}
    assert bot.deliver_pending(api, agent.settings, agent.store) == 1
    assert bot.deliver_pending(api, agent.settings, agent.store) == 0
    payload = api.call.call_args.args[1]
    assert (
        payload["chat_id"] == 456
        and payload["protect_content"]
        and payload["link_preview_options"]["is_disabled"]
    )


def test_revoke_before_delivery(agent):
    from ops_agent import owner_telegram_reads as reads

    bind(agent, "mission:read")
    request(agent, "/jack состояние служб")
    assert reads.run_one(agent.settings, agent.store)
    with agent.store.conn:
        agent.store.conn.execute("UPDATE owner_adapter_bindings SET active=0")
    api = Mock()
    assert bot.deliver_pending(api, agent.settings, agent.store) == 0
    api.call.assert_not_called()


@pytest.mark.parametrize(
    "attrs",
    [
        {"sender": 789, "chat": 789},
        {"sender": 789},
        {"chat": -100, "kind": "supergroup"},
        {"via_bot": {"id": 24}},
        {"forward_origin": {"type": "user"}},
        {"sender_chat": {"id": 456}},
    ],
)
def test_foreign_request(agent, attrs):
    from ops_agent import owner_telegram_reads as reads

    bind(agent, "club:read")
    request(agent, "/jack участники турнира 12", **attrs)
    assert not reads.run_one(agent.settings, agent.store)
    assert responses(agent) == []


def test_finance_scope_required(agent):
    bind(agent, "club:read")
    request(agent, "/jack заказ 72 турнир 12 с 2026-01-03T16:00 до 2026-01-04T04:00")
    assert "finance:read" in responses(agent)[0]["text"]


def test_binding_changed_in_queue(agent):
    from ops_agent import owner_telegram_reads as reads

    bind(agent, "club:read")
    request(agent, "/jack история игрока 5")
    with agent.store.conn:
        agent.store.conn.execute("UPDATE owner_adapter_bindings SET version=version+1")
    with patch("ops_agent.agent_tools.DomainTools.read_client") as read:
        assert reads.run_one(agent.settings, agent.store)
        read.assert_not_called()
    assert "привязк" in responses(agent)[0]["text"].lower()


def test_revoke_in_flight(agent):
    from ops_agent import owner_telegram_reads as reads

    bind(agent, "club:read")
    request(agent, "/jack история игрока 5")

    def fetch(*args):
        with agent.store.conn:
            agent.store.conn.execute("UPDATE owner_adapter_bindings SET active=0")
        return {"profile": {"phone": "secret"}}

    with patch.object(OwnerCore, "owner_workspace", side_effect=fetch):
        assert reads.run_one(agent.settings, agent.store)
    assert all("secret" not in r["text"] for r in responses(agent))


@pytest.mark.parametrize(
    "query,kind",
    [
        ("Покажи историю игрока 5", "player"),
        ("Найди игрока Ник", "find"),
        ("Календарь с 2026-02-01 по 2026-02-28", "calendar"),
        ("Покажи сводку владельца за вчера", "digest"),
        ("Посещаемость вчера", "attendance"),
        ("Сравнение продаж за вчера", "compare"),
        ("Цены закупок вчера", "prices"),
        ("Рефералы с 2026-02-01 по 2026-02-28", "referrals"),
        ("Отбор топ 3 турниры 12, 13", "qualify"),
        ("История обновлений", "releases"),
        ("Без карты турнир 12 с 2026-01-03T16:00 до 2026-01-04T04:00", "orders"),
        (
            "Сверь карта 79991234567 турнир 12 с 2026-01-03T16:00 до 2026-01-04T04:00",
            "reconcile",
        ),
        ("/owner /jack участники турнира 12", "roster"),
    ],
)
def test_examples(query, kind):
    from ops_agent import owner_telegram_reads as reads

    op, args = reads.parse(query)
    assert op == kind
    if op in ("calendar", "referrals"):
        assert args == ["2026-02-01T00:00:00+03:00", "2026-03-01T00:00:00+03:00"]


def test_catalog(agent):
    request(agent, "/capabilities")
    assert (
        "Отчёты OWNER"
        in agent.store.conn.execute("SELECT text FROM outgoing").fetchone()[0]
    )


def test_iiko_ambiguity(agent):
    from ops_agent import owner_telegram_reads as reads

    bind(agent, "club:read", "finance:read")
    request(agent, "Сверь заказ 72 турнир 12 с 2026-01-03T16:00 до 2026-01-04T04:00")
    reader = Mock()
    source = {
        "/users/": [
            dict(id=i, nickname=f"Player{i}", phone="9990000001", is_active=True)
            for i in [3, 9]
        ],
        "/tournaments/": [
            dict(id=12, title="Demo", started_at="2026-01-03T19:00:00+03:00")
        ],
        "/tournaments/12/participants/": [
            dict(id=5, tournament_id=12, user_id=3, status="REGISTERED", table_number=2)
        ],
    }
    reader.pages.side_effect = lambda path: [dict(x) for x in source[path]]
    reader.get.return_value = dict(
        tournament_id=12,
        start="2026-01-03T16:00:00+03:00",
        end="2026-01-04T04:00:00+03:00",
        fetched_at="2026-01-04T15:00:00+03:00",
        items=[
            dict(
                order="O1",
                order_number="72",
                source_id="S1",
                dish="entry",
                quantity=1,
                time="2026-01-03T19:02:00",
                card="9990000001",
            )
        ],
    )
    with patch("ops_agent.agent_tools.DomainTools.read_client", return_value=reader):
        assert reads.run_one(agent.settings, agent.store)
    text = responses(agent)[0]["text"]
    assert "несколько профилей" in text.lower()
    assert "Player3" in text and "Player9" in text and "2026-01-04T15:00" in text
    assert "не подтверждены" in text
    assert (
        agent.store.conn.execute("SELECT arguments FROM owner_read_jobs").fetchone()[0]
        is None
    )


def test_expired(agent):
    from ops_agent import owner_telegram_reads as reads

    bind(agent, "mission:read")
    request(agent, "/jack состояние служб")
    with agent.store.conn:
        agent.store.conn.execute("UPDATE owner_read_jobs SET created=0")
    with patch.object(OwnerCore, "owner_diagnostics") as health:
        assert reads.run_one(agent.settings, agent.store)
        health.assert_not_called()
    assert "срок" in responses(agent)[0]["text"]


def test_network_failure(agent):
    from ops_agent import owner_telegram_reads as reads

    bind(agent, "club:read")
    request(agent, "/jack история игрока 8")
    with patch.object(
        OwnerCore, "owner_workspace", side_effect=TimeoutError("private_url")
    ):
        assert reads.run_one(agent.settings, agent.store)
    assert "private_url" not in responses(agent)[0]["text"]
    assert "Источник" in responses(agent)[0]["text"]


def test_denied_foreign_destination(agent):
    from ops_agent import owner_telegram_reads as reads

    bind(agent, "mission:read")
    request(agent, "/jack состояние служб")
    assert reads.run_one(agent.settings, agent.store)
    with agent.store.conn:
        agent.store.conn.execute("UPDATE outgoing SET target_chat_id=-100")
    api = Mock()
    assert bot.deliver_pending(api, agent.settings, agent.store) == 0
    api.call.assert_not_called()


@pytest.mark.parametrize(
    "status,label",
    [
        ("partial_window", "часть строк находится за пределами периода"),
        ("conflicting_order_numbers", "противоречивые номера заказа"),
    ],
)
def test_incomplete_iiko_order_label(status, label):
    from ops_agent.owner_telegram_reads import render

    result = {
        "fetched_at": "2026-01-03T12:15:00+03:00",
        "tournament_ids_in_window": [42],
        "orders": [{"order": "72", "match_status": status, "items": []}],
    }
    assert label in render("reconcile", result, [42])[0]
