"""Private consent flow with the full poller logic and an in-memory OPS schema."""

import json
import sqlite3

import pytest

from ops_agent.core import OperationsAgent, Settings, Store
from ops_agent.owner_core import OwnerCore, identity_hash, VerifiedIdentity
from ops_agent.foundation_health import pulse

READ = ("club:read", "tasks:read", "finance:read", "supply:read", "mission:read")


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
    st = Store(s.database_path)
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    st.conn.backup(db)
    st.conn.close()
    st.conn = db
    a = OperationsAgent(s, st)
    OwnerCore(s, st, lambda _: None)
    pulse(db, "agent_runtime", "idle")
    try:
        yield a
    finally:
        st.conn.close()


def ask(a, n=1, action="подключить", sender=456, chat=456, kind="private", **attrs):
    a.process(
        {
            "update_id": n,
            "message": {
                "message_id": n,
                "from": {"id": sender, "is_bot": False},
                "chat": {"id": chat, "type": kind},
                "text": "/jack " + action,
                **attrs,
            },
        }
    )
    return a.store.conn.execute(
        "SELECT * FROM outgoing WHERE event_key=?", (f"owner-consent:{n}:card",)
    ).fetchone()


def click(
    a,
    card,
    n=2,
    actor=456,
    chat=456,
    kind="private",
    message_id=33,
    button=0,
    data=None,
    **attrs,
):
    cb = json.loads(card["reply_markup_json"])["inline_keyboard"][0][button][
        "callback_data"
    ]
    a.process(
        {
            "update_id": n,
            "callback_query": {
                "id": str(n),
                "from": {"id": actor, "is_bot": False},
                "data": data or cb,
                "message": {
                    "message_id": message_id,
                    "chat": {"type": kind, "id": chat},
                    "from": {"id": 789, "is_bot": True},
                    "text": card["text"],
                    **attrs,
                },
            },
        }
    )


def status(a):
    return [
        dict(r)
        for r in a.store.conn.execute(
            "SELECT * FROM owner_adapter_bindings WHERE channel='telegram'"
        )
    ]


def test_two_delivered_decisions_no_reenrolment(agent):
    from ops_agent.owner_telegram_reads import run_one

    card = ask(agent)
    assert card and not status(agent)
    assert all(x in card["text"] for x in READ)
    click(agent, card)
    assert not status(agent)
    agent.store.sent(card["id"], 33)
    click(agent, card, n=3)
    current = status(agent)
    assert (
        len(current) == 1 and current[0]["active"] == 1 and current[0]["version"] == 1
    )
    assert current[0]["identity_hash"] == identity_hash(
        VerifiedIdentity("https://api.telegram.org", "456", "telegram")
    )
    assert set(json.loads(current[0]["scopes"])) == set(READ)
    click(agent, card, n=4)
    assert status(agent) == current
    ask(agent, 5, "состояние служб")
    assert run_one(agent.settings, agent.store)
    assert agent.store.conn.execute(
        "SELECT id FROM outgoing WHERE event_key='owner-read:5:0'"
    ).fetchone()
    revoke = ask(agent, 6, "отозвать")
    assert revoke and status(agent) == current
    agent.store.sent(revoke["id"], 34)
    click(agent, revoke, n=7, message_id=34)
    assert status(agent)[0]["active"] == 0 and status(agent)[0]["version"] == 2
    assert not ask(agent, 8)
    click(agent, card, n=9)
    assert status(agent)[0]["active"] == 0
    assert (
        agent.store.conn.execute("SELECT COUNT(*) FROM owner_tg_read_audit").fetchone()[
            0
        ]
        == 2
    )
    assert not agent.store.conn.execute("SELECT 1 FROM owner_link_audit").fetchone()


@pytest.mark.parametrize(
    "kw",
    [
        {"chat": -100, "kind": "supergroup"},
        {"actor": 999},
        {"message_id": 99},
        {"forward_origin": {"type": "user"}},
        {"via_bot": {"id": 34}},
        {"text": "other rights"},
        {"data": "jread:grant:00000000000000000000000000000000"},
    ],
)
def test_bad_proof(agent, kw):
    card = ask(agent)
    agent.store.sent(card["id"], 33)
    click(agent, card, **kw)
    assert not status(agent)


@pytest.mark.parametrize(
    "kw",
    [
        {"sender": 789, "chat": 789},
        {"chat": -100, "kind": "supergroup"},
        {"forward_origin": {"type": "user"}},
        {"via_bot": {"id": 34}},
        {"reply_to_message": {"message_id": 1}},
        {"forward_date": 15},
    ],
)
def test_foreign_request(agent, kw):
    assert not ask(agent, **kw)
    assert not status(agent)


def test_cancel_is_final(agent):
    card = ask(agent)
    agent.store.sent(card["id"], 33)
    click(agent, card, button=1)
    click(agent, card, n=3)
    assert not status(agent)


def test_expired(agent):
    card = ask(agent)
    agent.store.sent(card["id"], 33)
    with agent.store.conn:
        agent.store.conn.execute("UPDATE owner_tg_read_pending SET expires=0")
    click(agent, card)
    assert not status(agent)


def test_existing_other_binding_and_race(agent):
    card = ask(agent)
    agent.store.sent(card["id"], 33)
    with agent.store.conn:
        agent.store.conn.execute(
            "INSERT INTO owner_adapter_bindings(identity_hash,channel,owner_id,scopes,active,version) VALUES('other','telegram',456,'[]',1,1)"
        )
    before = status(agent)
    click(agent, card)
    assert not ask(agent, 3)
    assert not ask(agent, 4, "отозвать")
    assert status(agent) == before


def test_newer_decision_replaces_old_card(agent):
    first = ask(agent)
    agent.store.sent(first["id"], 33)
    second = ask(agent, 2)
    agent.store.sent(second["id"], 34)
    click(agent, first, 3)
    assert not status(agent)
    click(agent, second, 4, message_id=34)
    assert len(status(agent)) == 1


def test_control_binding_untouched(agent):
    with agent.store.conn:
        agent.store.conn.execute(
            "INSERT INTO owner_adapter_bindings(identity_hash,channel,owner_id,scopes,active,version) VALUES('other','chatgpt',456,'[]',1,1)"
        )
    card = ask(agent)
    agent.store.sent(card["id"], 33)
    click(agent, card)
    assert len(status(agent)) == 1
    assert tuple(
        agent.store.conn.execute(
            "SELECT scopes,active,version FROM owner_adapter_bindings WHERE channel='chatgpt'"
        ).fetchone()
    ) == ("[]", 1, 1)


def test_private_delivery_and_readback(agent):
    from ops_agent import bot
    from unittest.mock import Mock

    card = ask(agent)
    api = Mock()
    api.call.return_value = {"message_id": 33}
    assert bot.deliver_pending(api, agent.settings, agent.store) == 1
    assert bot.deliver_pending(api, agent.settings, agent.store) == 0
    payload = api.call.call_args.args[1]
    assert payload["chat_id"] == 456 and payload["protect_content"]
    assert payload["reply_markup"] == json.loads(card["reply_markup_json"])
    assert not status(agent)
    click(agent, card)
    assert status(agent)[0]["active"] == 1
    assert bot.deliver_pending(api, agent.settings, agent.store) == 1
    assert "подключён" in api.call.call_args.args[1]["text"]


def test_readback_failure_rolls_back(agent):
    card = ask(agent)
    agent.store.sent(card["id"], 33)
    with agent.store.conn:
        agent.store.conn.execute("""
            CREATE TRIGGER mismatch AFTER INSERT ON owner_tg_read_audit
            BEGIN
              UPDATE owner_adapter_bindings SET active=0 WHERE id=NEW.binding_id;
            END""")
    with pytest.raises(RuntimeError, match="readback"):
        click(agent, card)
    assert not status(agent)
    assert not agent.store.conn.execute("SELECT * FROM owner_tg_read_audit").fetchone()
    assert not agent.store.conn.execute(
        "SELECT * FROM outgoing WHERE event_key='owner-consent:2:notice'"
    ).fetchone()


@pytest.mark.parametrize("kw", [
    {"forward_sender_name": "anonymous"},
    {"sender_business_bot": {"id": 789}},
    {"from": {"id": 456}},
    {"from": {"id": 456,"is_bot": True}},
])
def test_unverified_origin_no_proposal(agent, kw):
    assert not ask(agent, **kw)
    assert not agent.store.conn.execute(
        "SELECT * FROM outgoing WHERE event_key LIKE 'owner-read:%'"
    ).fetchone()
