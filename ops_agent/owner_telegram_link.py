"""One private Telegram consent per exact read profile. Never inherits OAuth rights."""

from __future__ import annotations

import json
import re
import secrets
import time

from . import owner_capabilities
from .agent_runtime import hash_value
from .owner_core import VerifiedIdentity, identity_hash, schema as owner_schema

READ = ("club:read", "tasks:read", "finance:read", "supply:read", "mission:read")
GRANT = json.dumps(READ)
TTL = 300
FORWARD_FIELDS = (
    "sender_chat",
    "forward_origin",
    "forward_date",
    "forward_from",
    "forward_from_chat",
    "forward_sender_name",
    "is_automatic_forward",
    "via_bot",
    "business_connection_id",
    "sender_business_bot",
    "external_reply",
)
ACTIONS = {"/jack подключить": "grant", "/jack отозвать": "revoke"}


def principal(actor):
    return VerifiedIdentity("https://api.telegram.org", str(actor), "telegram")


def schema(db):
    owner_schema(db)
    db.execute("""CREATE TABLE IF NOT EXISTS owner_tg_read_pending(
        owner_id INTEGER PRIMARY KEY, operation TEXT NOT NULL, fingerprint TEXT NOT NULL,
        token_hash TEXT NOT NULL, card_id INTEGER UNIQUE NOT NULL, issued REAL NOT NULL, expires REAL NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS owner_tg_read_audit(
        binding_id INTEGER NOT NULL, owner_id INTEGER NOT NULL, version INTEGER NOT NULL, operation TEXT NOT NULL,
        scopes TEXT NOT NULL, identity_hash TEXT NOT NULL, card_id INTEGER UNIQUE NOT NULL,
        decision_update INTEGER UNIQUE NOT NULL, decided REAL NOT NULL, PRIMARY KEY(binding_id,version))""")


def prior(db, actor, operation):
    """Only a never-bound account may grant, only this flow's original grant may revoke."""
    key = identity_hash(principal(actor))
    rows = db.execute(
        "SELECT * FROM owner_adapter_bindings WHERE channel='telegram' OR identity_hash=? LIMIT 2",
        (key,),
    ).fetchall()
    history = db.execute("SELECT * FROM owner_tg_read_audit LIMIT 2").fetchall()
    if operation == "grant":
        return (
            hash_value([operation, actor, key, READ])
            if not rows and not history
            else None
        )
    if operation != "revoke" or len(rows) != 1 or len(history) != 1:
        return None
    row, event = rows[0], history[0]
    if (
        row["channel"] != "telegram"
        or row["identity_hash"] != key
        or row["owner_id"] != actor
        or row["active"] != 1
        or row["version"] != 1
        or row["scopes"] != GRANT
        or event["binding_id"] != row["id"]
        or event["owner_id"] != actor
        or event["identity_hash"] != key
        or event["operation"] != "grant"
        or event["version"] != 1
        or event["scopes"] != GRANT
    ):
        return None
    return hash_value([operation, actor, key, READ, dict(row), dict(event)])


def card(operation):
    title = (
        "Подключить отчёты Telegram для владельца?"
        if operation == "grant"
        else "Отозвать доступ к отчётам Telegram?"
    )
    consequence = (
        "Только чтение в личном чате с ботом. Для отзыва используйте /jack отозвать."
        if operation == "grant"
        else "Доступ закроется. Повторное подключение в чате станет недоступно."
    )
    return "\n".join(
        [
            title,
            "club:read — турниры, контакты и история игроков",
            "tasks:read — задачи сотрудников и сроки",
            "finance:read — заказы и продажи iiko",
            "supply:read — закупочные цены",
            "mission:read — чтение поручений и состояния JACK",
            consequence,
            "Права ChatGPT не изменятся. Кнопки действуют 5 минут.",
        ]
    )


def markup(operation, nonce):
    label = (
        "Разрешить 5 прав чтения" if operation == "grant" else "Отозвать 5 прав чтения"
    )
    return {
        "inline_keyboard": [
            [
                {"text": label, "callback_data": f"jread:{operation}:{nonce}"},
                {"text": "Отмена", "callback_data": f"jread:cancel:{nonce}"},
            ]
        ]
    }


def verified_request(settings, message):
    return (
        owner_capabilities.authenticated(settings, message)
        and type(settings.owner_user_id) is int
        and type(message["chat"]["id"]) is int
        and message["from"].get("is_bot") is False
        and not any(k in message for k in FORWARD_FIELDS)
        and not message.get("reply_to_message")
        and type(message.get("message_id")) is int
        and message["message_id"] > 0
    )


def request(settings, store, update, message):
    if not verified_request(settings, message):
        return False
    operation = ACTIONS.get(str(message.get("text", "")).strip().casefold())
    if not operation:
        return False
    actor = settings.owner_user_id
    db = store.conn
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not store.record_update(update):
            return True
        schema(db)
        fingerprint = prior(db, actor, operation)
        db.execute("DELETE FROM owner_tg_read_pending WHERE owner_id=?", (actor,))
        if not fingerprint:
            store.queue(
                f"owner-consent:{update}:notice",
                actor,
                "Состояние привязки не допускает эту операцию. Доступ не изменён. Повторное подключение после отзыва требует отдельной проверки.",
            )
            return True
        nonce = secrets.token_hex(16)
        issued = time.time()
        oid = store.queue(
            f"owner-consent:{update}:card",
            actor,
            card(operation),
            markup=markup(operation, nonce),
        )
        db.execute(
            "INSERT INTO owner_tg_read_pending VALUES(?,?,?,?,?,?,?)",
            (
                actor,
                operation,
                fingerprint,
                hash_value(nonce),
                oid,
                issued,
                issued + TTL,
            ),
        )
    return True


def current(db, actor, row):
    p = db.execute(
        "SELECT * FROM owner_tg_read_pending WHERE owner_id=? AND card_id=?",
        (actor, row["id"]),
    ).fetchone()
    if (
        not p
        or row["target_chat_id"] != actor
        or row["text"] != card(p["operation"])
        or p["expires"] - p["issued"] != TTL
        or not p["issued"] <= time.time() < p["expires"]
        or p["fingerprint"] != prior(db, actor, p["operation"])
    ):
        return None
    try:
        buttons = json.loads(row["reply_markup_json"])
        nonce = buttons["inline_keyboard"][0][0]["callback_data"].split(":")[-1]
    except (ValueError, TypeError, AttributeError, KeyError, IndexError):
        return None
    if not secrets.compare_digest(
        p["token_hash"], hash_value(nonce)
    ) or buttons != markup(p["operation"], nonce):
        return None
    return p


def outgoing_allowed(settings, store, row):
    if (
        not owner_capabilities.enabled()
        or not settings.sending_enabled
        or row["target_chat_id"] != settings.owner_user_id
    ):
        return False
    if row["event_key"].endswith(":notice"):
        return not row["reply_markup_json"]
    return bool(current(store.conn, settings.owner_user_id, row))


def decide(settings, store, update, callback):
    actor = settings.owner_user_id
    msg = callback.get("message") or {}
    chat = msg.get("chat") or {}
    sender = callback.get("from") or {}
    origin = msg.get("from") or {}
    match = re.fullmatch(
        r"jread:(grant|revoke|cancel):([0-9a-f]{32})", callback.get("data") or ""
    )
    if (
        not match
        or not settings.sending_enabled
        or not owner_capabilities.enabled()
        or type(actor) is not int
        or actor <= 0
        or type(sender.get("id")) is not int
        or sender["id"] != actor
        or sender.get("is_bot") is not False
        or not isinstance(origin, dict)
        or origin.get("is_bot") is not True
        or type(chat.get("id")) is not int
        or chat["id"] != actor
        or chat.get("type") != "private"
        or type(msg.get("message_id")) is not int
        or msg["message_id"] <= 0
        or any(k in msg for k in FORWARD_FIELDS)
        or callback.get("inline_message_id")
    ):
        return
    db = store.conn
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not store.record_update(update):
            return
        schema(db)
        row = db.execute(
            """SELECT o.* FROM owner_tg_read_pending p JOIN outgoing o ON o.id=p.card_id
          WHERE p.owner_id=? AND o.sent_at IS NOT NULL AND o.sent_message_id=?""",
            (actor, msg["message_id"]),
        ).fetchone()
        if not row or msg.get("text") != row["text"]:
            return
        p = current(db, actor, row)
        if (
            not p
            or not secrets.compare_digest(p["token_hash"], hash_value(match[2]))
            or match[1] not in ("cancel", p["operation"])
        ):
            return
        db.execute("DELETE FROM owner_tg_read_pending WHERE owner_id=?", (actor,))
        if match[1] == "cancel":
            store.queue(
                f"owner-consent:{update}:notice", actor, "Отменено. Права не изменены."
            )
            return
        key = identity_hash(principal(actor))
        if p["operation"] == "grant":
            bid = db.execute(
                """INSERT INTO owner_adapter_bindings(identity_hash,channel,owner_id,scopes,active,version)
                VALUES(?,'telegram',?,?,1,1)""",
                (key, actor, GRANT),
            ).lastrowid
            version = 1
            reply = "Доступ Telegram на чтение подключён. Команда /jack покажет примеры запросов."
        else:
            bid = db.execute(
                "SELECT id FROM owner_adapter_bindings WHERE identity_hash=?", (key,)
            ).fetchone()[0]
            updated = db.execute(
                """UPDATE owner_adapter_bindings SET active=0,version=2
                WHERE id=? AND identity_hash=? AND channel='telegram' AND owner_id=? AND active=1 AND version=1 AND scopes=?""",
                (bid, key, actor, GRANT),
            )
            if updated.rowcount != 1:
                raise RuntimeError("Telegram binding changed")
            version = 2
            reply = "Доступ Telegram к отчётам отозван."
        db.execute(
            "INSERT INTO owner_tg_read_audit VALUES(?,?,?,?,?,?,?,?,?)",
            (
                bid,
                actor,
                version,
                p["operation"],
                GRANT,
                key,
                row["id"],
                update,
                time.time(),
            ),
        )
        verified = db.execute(
            """SELECT 1 FROM owner_adapter_bindings b
            JOIN owner_tg_read_audit a ON a.binding_id=b.id AND a.version=b.version
            AND a.identity_hash=b.identity_hash AND a.scopes=b.scopes AND a.owner_id=b.owner_id
            WHERE b.id=? AND b.version=? AND b.owner_id=? AND b.identity_hash=?
            AND b.channel='telegram' AND b.active=? AND b.scopes=?
            AND a.operation=? AND a.card_id=? AND a.decision_update=?""",
            (bid, version, actor, key, int(version == 1), GRANT, p["operation"], row["id"], update),
        ).fetchone()
        if not verified:
            raise RuntimeError("Telegram binding readback failed")
        store.queue(f"owner-consent:{update}:notice", actor, reply)
