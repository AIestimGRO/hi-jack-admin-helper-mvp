"""Self-service Mini App links. The caller must be the authenticated v3 bridge.

An issued proof reserves the source for ten minutes. Only confirmation by the
same Mini App identity after the local commit turns that proof into a mapping.
No client, session, balance or permission is created or modified here.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import time
import uuid
from typing import Literal

from fastapi import BackgroundTasks, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app import miniapp_native_identity as ident
from app.db import transaction
from app.services import quiz_mail
from app.services.quiz_identity import generate_email_code, normalize_email


CODE_TTL = 300
RESERVATION_TTL = 600
ATTEMPTS = 5
RATE_WINDOW = 3600
EMAIL_REQUIRED = {"schema_version": 3, "status": "email_required"}


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["auto", "send", "verify", "confirm"]
    source_instance: str = Field(pattern=r"^[A-Za-z0-9_-]{16,80}$")
    identity_id: uuid.UUID
    telegram_id: str | None = Field(pattern=r"^[1-9][0-9]{0,15}$")
    email: str | None = Field(default=None, max_length=254)
    challenge_id: uuid.UUID | None = None
    code: str | None = Field(default=None, pattern=r"^[0-9]{6}$")
    proof_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def exact_fields(self):
        required = {"auto": set(), "send": {"email"}, "verify": {"challenge_id", "code"},
                    "confirm": {"proof_id"}}[self.action]
        if (self.model_fields_set != required | {"action", "source_instance", "identity_id", "telegram_id"}
                or any(not getattr(self, field) for field in required)
                or (self.telegram_id and int(self.telegram_id) >= 2**52)):
            raise ValueError("Invalid request")
        return self


def _now():
    return int(time.time())


def enabled():
    return os.getenv("HJC_MINIAPP_SELF_LINK_ENABLED") == "true"


def _schema(db):
    # Executing these separately preserves the surrounding BEGIN IMMEDIATE.
    db.execute("""CREATE TABLE IF NOT EXISTS miniapp_self_telegram(
        account_id INTEGER PRIMARY KEY, client_id INTEGER NOT NULL,
        telegram_id TEXT NOT NULL, snapshot TEXT NOT NULL, verified_at INTEGER NOT NULL)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS miniapp_self_changed_tg
        AFTER UPDATE OF telegram_user_id,telegram_id,app_user_id ON clients
        WHEN OLD.telegram_user_id IS NOT NEW.telegram_user_id OR OLD.telegram_id IS NOT NEW.telegram_id
             OR OLD.app_user_id IS NOT NEW.app_user_id
        BEGIN DELETE FROM miniapp_self_telegram WHERE client_id=OLD.id; END""")
    db.execute("""CREATE TABLE IF NOT EXISTS miniapp_self_challenges(
        id TEXT PRIMARY KEY, identity_id TEXT NOT NULL, source_instance TEXT NOT NULL,
        telegram_id TEXT, email_tag TEXT NOT NULL, account_id INTEGER, snapshot TEXT,
        code_tag TEXT NOT NULL, created INTEGER NOT NULL, attempts INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS miniapp_self_links(
        proof_id TEXT PRIMARY KEY, identity_id TEXT UNIQUE NOT NULL, source_instance TEXT NOT NULL,
        telegram_id TEXT UNIQUE, client_id INTEGER UNIQUE NOT NULL, account_id INTEGER UNIQUE NOT NULL,
        snapshot TEXT NOT NULL, method TEXT NOT NULL CHECK(method IN ('telegram','email')),
        created INTEGER NOT NULL, confirmed INTEGER)""")


def _has(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


def _snapshot(row):
    # Session and address changes invalidate challenges as well as native access.
    fields = ("id", "client_id", "session_version", "email_verified_at", "email_normalized",
              "telegram_user_id", "telegram_id", "app_user_id")
    return hashlib.sha256(json.dumps([row[k] for k in fields]).encode()).hexdigest()


def _tag(key, *parts):
    message = json.dumps(["miniapp-self-v1", *parts], separators=(",", ":")).encode()
    return hmac.new(key.encode(), message, hashlib.sha256).hexdigest()


def _address(value):
    try:
        cleaned = normalize_email(value)
    except ValueError:
        return None
    if not cleaned or any(ch in cleaned for ch in '<>,:;()[]"\\') or not cleaned.isprintable():
        return None
    return cleaned


def _account(db, *, account_id=None, address=None, telegram=None):
    if account_id is not None:
        column, value = "a.id", account_id
    elif address is not None:
        column, value = "a.email_normalized", address
    elif telegram is not None:
        column, value = "c.telegram_user_id", telegram
    else:
        return None
    rows = db.execute(f"""SELECT a.*, c.first_name,c.nickname,c.username,c.telegram_user_id,
            c.telegram_id,c.app_user_id,c.phone_raw,c.phone_full,c.phone_local
        FROM member_accounts a JOIN clients c ON c.id=a.client_id
        WHERE {column}=? AND a.is_active=1 AND trim(a.email_verified_at)<>''""", (value,)).fetchall()
    if len(rows) != 1:
        return None
    row = rows[0]
    if (row["app_user_id"] not in (None, "") or not row["email_normalized"]
            or _address(row["email"]) != row["email_normalized"]):
        return None
    return row


def record_oidc(db, account_id, client_id, telegram_id):
    """Call only from the successful, authenticated account OIDC callback."""
    if not enabled():
        return
    _schema(db)
    row = _account(db, account_id=account_id)
    if row and row["client_id"] == client_id and row["telegram_user_id"] == telegram_id:
        db.execute("""INSERT OR REPLACE INTO miniapp_self_telegram
            (account_id,client_id,telegram_id,snapshot,verified_at) VALUES(?,?,?,?,?)""",
            (account_id, client_id, telegram_id, _snapshot(row), _now()))


def _matches(db, row, q, method):
    if not row:
        return False
    tg = q.telegram_id
    client, account = row["client_id"], row["id"]
    current = row["telegram_user_id"] or None
    legacy = row["telegram_id"] or None
    if (current and current != tg) or (legacy and legacy != current):
        return False
    if tg and db.execute("""SELECT 1 FROM clients WHERE id<>? AND
            (telegram_user_id=? OR telegram_id=?)""", (client,tg,tg)).fetchone():
        return False
    if method == "telegram":
        if not tg or current != tg or not db.execute("""SELECT 1 FROM miniapp_self_telegram
                WHERE account_id=? AND client_id=? AND telegram_id=? AND snapshot=?""",
                (account,client,tg,_snapshot(row))).fetchone():
            return False
    # A raw matching ID can only supplement possession of that same account's
    # verified email. Another user's TG or a legacy mapping cannot be replaced.
    for table in ("miniapp_native_bindings", "miniapp_native_revocations"):
        if _has(db, table) and db.execute(f"""SELECT 1 FROM {table}
                WHERE client_id=? OR account_id=? OR identity_id=?""",
                (client,account,str(q.identity_id))).fetchone():
            return False
    if _has(db, "miniapp_phone_receipts") and db.execute("""SELECT 1 FROM miniapp_phone_receipts
            WHERE (client_id=? OR account_id=? OR telegram_id=?) AND
            NOT (client_id=? AND account_id=? AND telegram_id IS ? AND instance=?)""",
            (client,account,tg,client,account,tg,q.source_instance)).fetchone():
        return False
    return True


def _target(q):
    return str(q.identity_id), q.source_instance, q.telegram_id


def _available(db, row, q):
    return not db.execute("""SELECT 1 FROM miniapp_self_links
        WHERE client_id=? OR account_id=? OR identity_id=? OR telegram_id=?""",
        (row["client_id"],row["id"],str(q.identity_id),q.telegram_id)).fetchone()


def _reserve(db, row, q, method, now):
    proof = str(uuid.uuid4())
    db.execute("""INSERT INTO miniapp_self_links
        (proof_id,identity_id,source_instance,telegram_id,client_id,account_id,snapshot,method,created)
        VALUES(?,?,?,?,?,?,?,?,?)""", (proof,*_target(q),row["client_id"],row["id"],_snapshot(row),method,now))
    return db.execute("SELECT * FROM miniapp_self_links WHERE proof_id=?", (proof,)).fetchone()


def _valid(db, link, q):
    if not link or (link["identity_id"],link["source_instance"],link["telegram_id"]) != _target(q):
        return None
    row = _account(db, account_id=link["account_id"])
    if (not row or row["client_id"] != link["client_id"] or _snapshot(row) != link["snapshot"]
            or not _matches(db,row,q,link["method"])):
        return None
    return row


def _receipt(link):
    return {"schema_version":3, "status":"linked", "source_instance":link["source_instance"],
            "identity_id":link["identity_id"], "telegram_id":link["telegram_id"],
            "client_id":link["client_id"], "source_account_id":link["account_id"],
            "proof_id":link["proof_id"], "method":link["method"]}


def confirmed(db, identity_id, client_id):
    """The legacy principal must never stand in for a confirmed self-service proof."""
    return _has(db, "miniapp_self_links") and db.execute("""SELECT 1 FROM miniapp_self_links
        WHERE confirmed IS NOT NULL AND (client_id=? OR identity_id=?)""",
        (client_id,str(identity_id))).fetchone()


def member(db, q):
    if (not enabled() or q.phone_tag is not None or q.phone_proof_id is not None
            or q.binding_id is not None or not q.source_account_id or not _has(db,"miniapp_self_links")):
        raise ident.unavailable()
    link = db.execute("""SELECT * FROM miniapp_self_links WHERE proof_id=? AND confirmed IS NOT NULL
        AND client_id=? AND account_id=?""", (str(q.self_proof_id),q.client_id,q.source_account_id)).fetchone()
    row = _valid(db,link,q)
    if not row:
        raise ident.unavailable()
    return row


def _deliver(settings, challenge, address, code):
    try:
        quiz_mail.send_member_email_code(
            host=settings.smtp_host, port=settings.smtp_port, username=settings.smtp_username,
            password=settings.smtp_password, sender=settings.smtp_from, starttls=settings.smtp_starttls,
            recipient=address, code=code, purpose="miniapp_link", expires_minutes=CODE_TTL//60)
    except Exception:
        # Never log recipient, code or SMTP exceptions. Failed deliveries cannot be redeemed.
        with transaction(settings.db_path) as db:
            db.execute("UPDATE miniapp_self_challenges SET attempts=0 WHERE id=?", (challenge,))


def _send(db, q, now, settings, tasks):
    if not settings.smtp_host or not settings.smtp_from or len(settings.secret_key) < 32:
        raise ident.unavailable()
    challenge = str(uuid.uuid4())
    sent = {"schema_version":3, "status":"code_sent", "challenge_id":challenge}
    address = _address(q.email)
    if not address:
        return sent
    email_tag = _tag(settings.secret_key, "address", address)
    recent = db.execute("""SELECT COUNT(*), MAX(created) FROM miniapp_self_challenges
        WHERE email_tag=? OR identity_id=? OR telegram_id=?""",
        (email_tag,str(q.identity_id),q.telegram_id)).fetchone()
    if recent[0] >= 5 or (recent[0] and recent[1] > now - 60):
        return sent
    row = _account(db,address=address)
    if not _matches(db,row,q,"email") or not _available(db,row,q):
        row = None
    db.execute("UPDATE miniapp_self_challenges SET attempts=0 WHERE identity_id=?", (str(q.identity_id),))
    code = generate_email_code()
    db.execute("""INSERT INTO miniapp_self_challenges
        (id,identity_id,source_instance,telegram_id,email_tag,account_id,snapshot,code_tag,created,attempts)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (challenge,*_target(q),email_tag,row["id"] if row else None,_snapshot(row) if row else None,
         _tag(settings.secret_key, "otp", challenge, code),now,ATTEMPTS))
    if row:
        tasks.add_task(_deliver, settings, challenge, row["email_normalized"], code)
    return sent


def _verify(db, q, now, key):
    challenge = str(q.challenge_id)
    entry = db.execute("""SELECT * FROM miniapp_self_challenges WHERE id=? AND identity_id=?
        AND source_instance=? AND telegram_id IS ? AND attempts>0 AND created>?""",
        (challenge,*_target(q),now-CODE_TTL)).fetchone()
    if not entry:
        return None
    # Failure must be committed too; the route raises only outside transaction().
    db.execute("UPDATE miniapp_self_challenges SET attempts=attempts-1 WHERE id=?", (challenge,))
    expected = _tag(key, "otp", challenge, q.code)
    if not hmac.compare_digest(entry["code_tag"],expected) or not entry["account_id"]:
        return None
    db.execute("UPDATE miniapp_self_challenges SET attempts=0 WHERE id=?", (challenge,))
    row = _account(db, account_id=entry["account_id"])
    if (not _matches(db,row,q,"email") or not _available(db,row,q)
            or _snapshot(row) != entry["snapshot"]):
        return None
    return _receipt(_reserve(db,row,q,"email",now))


def _process(settings, q, tasks):
    now = _now()
    with transaction(settings.db_path) as db:
        _schema(db)
        db.execute("DELETE FROM miniapp_self_challenges WHERE created<=?", (now-RATE_WINDOW,))
        db.execute("DELETE FROM miniapp_self_links WHERE confirmed IS NULL AND created<=?", (now-RESERVATION_TTL,))
        if q.action == "send":
            return _send(db,q,now,settings,tasks)
        if q.action == "verify":
            return _verify(db,q,now,settings.secret_key)
        link = db.execute("SELECT * FROM miniapp_self_links WHERE identity_id=?", (str(q.identity_id),)).fetchone()
        if q.action == "confirm":
            if not _valid(db,link,q) or link["proof_id"] != str(q.proof_id):
                return None
            db.execute("UPDATE miniapp_self_links SET confirmed=COALESCE(confirmed,?) WHERE proof_id=?",
                       (now,link["proof_id"]))
            return _receipt(link)
        if link:
            return _receipt(link) if _valid(db,link,q) else EMAIL_REQUIRED
        row = _account(db,telegram=q.telegram_id)
        if _matches(db,row,q,"telegram") and _available(db,row,q):
            return _receipt(_reserve(db,row,q,"telegram",now))
        return EMAIL_REQUIRED


def install(api, app):
    @api.post(ident.SELF_LINK)
    def self_link(request: Request, query: Query, tasks: BackgroundTasks):
        if ident.machine_auth(request) != query.source_instance or not enabled():
            raise ident.unavailable()
        answer = _process(app.state.settings,query,tasks)
        if answer is None:
            raise ident.unavailable()
        return answer
