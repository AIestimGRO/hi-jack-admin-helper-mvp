"""Legacy members only. A matching phone never logs anyone in.

Requires the existing member login, one-time code, authenticated player and
independent operator review. Only keyed digests travel over the bridge.
"""
import hashlib
import hmac
import os
import re
import sqlite3

from fastapi import HTTPException


def mobile(raw):
    digits = re.sub(r"[ ()-]", "", str(raw or "").strip())
    match = re.fullmatch(r"(?:\+?7|8)?(9[0-9]{9})", digits)
    return "7" + match[1] if match else None


def unavailable():
    return HTTPException(404, "proof_unavailable")


def enabled():
    return os.getenv("HJC_MINIAPP_PHONE_PROOF_ENABLED") == "true"


def digest(purpose, *fields):
    token = os.environ.get("HJC_MINIAPP_LINK_TOKEN", "")
    if not enabled() or len(token) < 32 or os.getenv("HJC_MINIAPP_LINK_ENABLED") != "true":
        raise unavailable()
    message = "|".join((purpose, *map(str, fields)))
    return hmac.new(token.encode(), message.encode(), hashlib.sha256).hexdigest()


def source(db, client_id, account_id, version, tg=None):
    rows = db.execute("""SELECT a.*, c.first_name,c.nickname,c.username,c.telegram_user_id,
                        c.telegram_id,c.app_user_id,c.phone_raw,c.phone_full,c.phone_local
                         FROM clients c JOIN member_accounts a ON c.id=a.client_id
                         WHERE c.id=?""", (client_id,)).fetchall()
    if len(rows) != 1:
        raise unavailable()
    row = rows[0]
    if (row["id"] != account_id or row["session_version"] != version
            or not row["is_active"] or not row["email_verified_at"]
            or any(row[k] not in (None, "") for k in ("telegram_user_id", "telegram_id", "app_user_id"))):
        raise unavailable()
    fields = ("phone_raw", "phone_full", "phone_local")
    phones = {mobile(row[k]) for k in fields if row[k]}
    if len(phones) != 1 or None in phones:
        raise unavailable()
    phone = phones.pop()
    for other in db.execute("SELECT phone_raw,phone_full,phone_local FROM clients WHERE id<>?", (client_id,)):
        if any(mobile(x) == phone for x in other):
            raise unavailable()
    if tg and db.execute("SELECT 1 FROM clients WHERE telegram_user_id=? OR telegram_id=?", (tg, tg)).fetchone():
        raise unavailable()
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='miniapp_native_bindings'").fetchone():
        if db.execute("SELECT 1 FROM miniapp_native_bindings WHERE client_id=? OR account_id=?",
                      (client_id, account_id)).fetchone():
            raise unavailable()
    marker = digest("jackside-enrollment-v1", client_id, account_id, version, row["email_verified_at"], phone)
    return row, phone, marker


def issue_marker(db, member):
    _, _, marker = source(db, member["client_id"], member["id"], member["session_version"])
    return "phone:" + marker


def validate(db, proof, query=None, *, consume=False):
    """The issuing login has to remain active until the two-sided review."""
    if not enabled():
        return False
    if not db.execute("""SELECT 1 FROM member_sessions WHERE id=? AND account_id=?
                          AND session_version=? AND revoked_at IS NULL
                          AND julianday(expires_at)>julianday('now')""",
                      (proof["session_id"],proof["account_id"],proof["session_version"])).fetchone():
        return False
    tg = query.telegram_id if query else None
    _, number, marker = source(db, proof["client_id"], proof["account_id"], proof["session_version"], tg)
    if not hmac.compare_digest(proof["telegram_id"], "phone:" + marker):
        return False
    if not query:
        return True
    expected = digest("jackside-phone-v1", proof["source_instance"], tg, number)
    if not hmac.compare_digest(query.phone_tag or "", expected):
        return False
    if consume:
        # Keep the receipt separate from expiring codes. No phone, email or session secret.
        db.execute("""CREATE TABLE IF NOT EXISTS miniapp_phone_receipts(
            proof_id TEXT PRIMARY KEY, client_id INTEGER NOT NULL, account_id INTEGER NOT NULL,
            version INTEGER NOT NULL, instance TEXT NOT NULL, telegram_id TEXT NOT NULL, marker TEXT NOT NULL)""")
        db.execute("INSERT INTO miniapp_phone_receipts VALUES(?,?,?,?,?,?,?)",
                   (proof["id"],proof["client_id"],proof["account_id"],proof["session_version"],
                    proof["source_instance"],tg,marker))
    else:
        member(db, query, proof["id"])
    return True


def member(db, query, proof_id):
    if not enabled() or not query.telegram_id or not query.phone_tag or not proof_id:
        raise unavailable()
    try:
        row = db.execute("""SELECT * FROM miniapp_phone_receipts WHERE proof_id=? AND instance=?
                            AND client_id=? AND telegram_id=?""",
                         (str(proof_id), query.source_instance, query.client_id, query.telegram_id)).fetchone()
    except sqlite3.Error:
        raise unavailable() from None
    if not row:
        raise unavailable()
    account, phone, marker = source(db, row["client_id"], row["account_id"], row["version"], query.telegram_id)
    tag = digest("jackside-phone-v1", query.source_instance, query.telegram_id, phone)
    if not hmac.compare_digest(marker, row["marker"]) or not hmac.compare_digest(tag, query.phone_tag):
        raise unavailable()
    return account
