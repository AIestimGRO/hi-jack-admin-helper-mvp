"""Source-side browser link proof v2; internal services only, no exposed route.

The independently authenticated club browser will supply a random target
binding. A recent authenticated existing JACKSIDE member session proves the
source account. No phone/email comparison, new account, merge or award.
A proof is not an approved link or an authentication grant.
"""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from fastapi import HTTPException
from app.db import transaction
from app.miniapp_link import config, _digest, _now, TTL, REVIEW_TTL, CODE
from app.services.member_accounts import authenticated_member

DIGEST = re.compile(r"[0-9a-f]{64}", re.ASCII)


def _config():
    cfg = config()
    if not cfg or os.getenv("HJC_MINIAPP_BROWSER_LINK_ENABLED") != "true":
        raise HTTPException(404, "not_found")
    return cfg


def target_digest(token):
    if not isinstance(token, str) or not CODE.fullmatch(token):
        raise HTTPException(404, "proof_unavailable")
    return hashlib.sha256(("jack-browser-target-v1:" + token).encode("ascii")).hexdigest()


def _schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS miniapp_browser_link_proofs (
        id TEXT PRIMARY KEY, code_digest TEXT NOT NULL UNIQUE,
        target_digest TEXT NOT NULL, source_instance TEXT NOT NULL,
        client_id INTEGER NOT NULL, account_id INTEGER NOT NULL,
        session_id INTEGER NOT NULL, session_version INTEGER NOT NULL,
        email_verified_at TEXT NOT NULL, telegram_snapshot TEXT, app_user_snapshot TEXT,
        legacy_telegram_snapshot TEXT, binding_schema_version INTEGER NOT NULL DEFAULT 0,
        created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, consumed_at INTEGER
    )""")
    columns={row["name"] for row in conn.execute("PRAGMA table_info(miniapp_browser_link_proofs)")}
    if "legacy_telegram_snapshot" not in columns:
        conn.execute("ALTER TABLE miniapp_browser_link_proofs ADD COLUMN legacy_telegram_snapshot TEXT")
    if "binding_schema_version" not in columns:
        conn.execute("ALTER TABLE miniapp_browser_link_proofs ADD COLUMN binding_schema_version INTEGER NOT NULL DEFAULT 0")
    conn.execute("""CREATE INDEX IF NOT EXISTS ix_miniapp_browser_link_account
        ON miniapp_browser_link_proofs(account_id,created_at)""")


def _valid_source(conn, row):
    # Old proofs did not cover the separate imported Telegram field. They
    # cannot authorize a new link even if the modern field was empty.
    if "binding_schema_version" not in row.keys() or row["binding_schema_version"]!=2:
        return False
    member = conn.execute("""SELECT a.id,c.telegram_user_id,c.telegram_id,c.app_user_id FROM member_accounts a
        JOIN member_sessions s ON s.account_id=a.id JOIN clients c ON c.id=a.client_id
        WHERE a.id=? AND a.client_id=? AND a.is_active=1
        AND a.email_verified_at=? AND a.email_verified_at<>''
        AND a.session_version=? AND s.id=? AND s.session_version=a.session_version
        AND s.revoked_at IS NULL AND julianday(s.expires_at)>julianday('now')""",
        (row["account_id"], row["client_id"], row["email_verified_at"],
         row["session_version"], row["session_id"])).fetchone()
    if (not member or member["telegram_user_id"] != row["telegram_snapshot"]
            or member["telegram_id"] != row["legacy_telegram_snapshot"]
            or member["app_user_id"] != row["app_user_snapshot"]):
        return False
    # Existing bindings are conflict/review evidence only, not the proof.
    tg = row["telegram_snapshot"]
    app_id = row["app_user_snapshot"]
    legacy_tg = row["legacy_telegram_snapshot"]
    if tg and not re.fullmatch(r"[1-9][0-9]{0,15}", str(tg)):
        return False
    if tg and legacy_tg and str(tg)!=str(legacy_tg):
        return False
    for value in {tg,legacy_tg} - {None,""}:
        if conn.execute("SELECT COUNT(*) FROM clients WHERE telegram_user_id=? OR telegram_id=?", (value,value)).fetchone()[0]!=1:
            return False
    if app_id and conn.execute("SELECT COUNT(*) FROM clients WHERE app_user_id=?", (app_id,)).fetchone()[0] != 1:
        return False
    return True


def issue(db_path, settings, member_token, target_token):
    cfg = _config()
    td = target_digest(target_token)
    if not settings.member_portal_enabled or not settings.secure_cookie:
        raise HTTPException(404, "not_found")
    now = _now()
    with transaction(db_path) as conn:
        member = authenticated_member(conn, secret_key=settings.secret_key, token=member_token, touch=False)
        if not member or not member["email_verified_at"]:
            raise HTTPException(403, "member_required")
        session = conn.execute("SELECT created_at FROM member_sessions WHERE id=?",
                               (member["member_session_id"],)).fetchone()
        try:
            created = datetime.fromisoformat(session["created_at"].replace("Z", "+00:00"))
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            fresh = 0 <= now - int(created.timestamp()) <= 300
        except (ValueError, TypeError, KeyError, AttributeError, IndexError):
            fresh = False
        if not fresh:
            raise HTTPException(403, "recent_member_login_required")
        client = conn.execute("SELECT telegram_user_id,telegram_id,app_user_id FROM clients WHERE id=?",
                              (member["client_id"],)).fetchone()
        if not client:
            raise HTTPException(409, "mapping_unavailable")
        row = dict(account_id=member["id"], client_id=member["client_id"],
                   session_id=member["member_session_id"], session_version=member["session_version"],
                   email_verified_at=member["email_verified_at"], telegram_snapshot=client["telegram_user_id"],
                   app_user_snapshot=client["app_user_id"],legacy_telegram_snapshot=client["telegram_id"],
                   binding_schema_version=2)
        if not _valid_source(conn, row):
            raise HTTPException(409, "mapping_unavailable")
        _schema(conn)
        conn.execute("DELETE FROM miniapp_browser_link_proofs WHERE created_at<?", (now-REVIEW_TTL-TTL,))
        recent = conn.execute("""SELECT COUNT(*),MAX(created_at) FROM miniapp_browser_link_proofs
            WHERE account_id=? AND created_at>=?""", (row["account_id"], now-600)).fetchone()
        if recent[0] >= 3 or (recent[1] is not None and recent[1] > now-30):
            raise HTTPException(429, "try_later")
        conn.execute("UPDATE miniapp_browser_link_proofs SET expires_at=? WHERE account_id=? AND consumed_at IS NULL",
                     (now, row["account_id"]))
        code = secrets.token_urlsafe(32)
        conn.execute("""INSERT INTO miniapp_browser_link_proofs(id,code_digest,target_digest,source_instance,
            client_id,account_id,session_id,session_version,email_verified_at,telegram_snapshot,app_user_snapshot,
            legacy_telegram_snapshot,binding_schema_version,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (str(uuid.uuid4()), _digest(code), td, cfg[1], row["client_id"], row["account_id"],
             row["session_id"], row["session_version"], row["email_verified_at"], row["telegram_snapshot"],
             row["app_user_snapshot"],row["legacy_telegram_snapshot"],row["binding_schema_version"],now,now+TTL))
        return code


def _receipt(row):
    return {"schema_version":2, "proof_id":row["id"], "source_instance":row["source_instance"],
            "client_id":row["client_id"], "source_account_id":row["account_id"],
            "target_digest":row["target_digest"], "expires_at":row["consumed_at"]+REVIEW_TTL,
            "source_has_telegram":bool(row["telegram_snapshot"] or row["legacy_telegram_snapshot"]),
            "source_has_app_user_binding":bool(row["app_user_snapshot"])}


def _scope(instance, td):
    cfg = _config()
    if instance != cfg[1] or not isinstance(td, str) or not DIGEST.fullmatch(td):
        raise HTTPException(404, "proof_unavailable")


def redeem(db_path, *, code, target_digest, source_instance):
    # Future caller must use a distinct authenticated machine endpoint and
    # derive the target digest from the currently authenticated club session.
    _scope(source_instance, target_digest)
    now = _now()
    with transaction(db_path) as conn:
        _schema(conn)
        row = conn.execute("SELECT * FROM miniapp_browser_link_proofs WHERE code_digest=?", (_digest(code),)).fetchone()
        if (not row or row["consumed_at"] is not None or row["expires_at"] <= now
                or row["source_instance"] != source_instance
                or not hmac.compare_digest(row["target_digest"], target_digest)
                or not _valid_source(conn, row)):
            raise HTTPException(404, "proof_unavailable")
        conn.execute("UPDATE miniapp_browser_link_proofs SET consumed_at=? WHERE id=?", (now, row["id"]))
        return _receipt(dict(row, consumed_at=now))


def check(db_path, *, proof_id, client_id, source_account_id, target_digest, source_instance):
    _scope(source_instance, target_digest)
    try:
        proof_id = str(uuid.UUID(str(proof_id)))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(404, "proof_unavailable") from None
    if type(client_id) is not int or type(source_account_id) is not int:
        raise HTTPException(404, "proof_unavailable")
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri()+"?mode=ro", uri=True, timeout=3)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        try:
            row = conn.execute("SELECT * FROM miniapp_browser_link_proofs WHERE id=?", (proof_id,)).fetchone()
        except sqlite3.Error:
            raise HTTPException(404, "proof_unavailable") from None
        if (not row or row["consumed_at"] is None or row["consumed_at"]+REVIEW_TTL <= _now()
                or row["source_instance"] != source_instance or row["client_id"] != client_id
                or row["account_id"] != source_account_id
                or not hmac.compare_digest(row["target_digest"], target_digest)
                or not _valid_source(conn, row)):
            raise HTTPException(404, "proof_unavailable")
        return _receipt(row)
