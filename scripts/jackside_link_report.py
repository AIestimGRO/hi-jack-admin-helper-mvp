"""Aggregate JACKSIDE link readiness in a detached SQLite backup.

Run: python scripts/jackside_link_report.py /path/to/offline-copy.sqlite
Only supply a complete, closed copy from the SQLite backup API. Never point
immutable mode at a changing database. No application imports, mail or network.

The categories partition member_accounts. Signals overlap and count accounts,
not events. A candidate still requires a matching authenticated Mini identity,
a free target and, for email, successful code verification. Existing reservations
and confirmed rows describe source state only, not current access. Historical
quiz methods, archived OIDC subjects and redeemed legacy codes never authorize
a link. Old phone receipts require additional Mini instance context.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path


CATEGORIES = (
    "inactive", "unverified_email", "invalid_email", "conflict", "legacy_binding",
    "legacy_receipt_review", "self_confirmed", "reserved", "auto_candidate",
    "email_only", "email_matching_tg",
)
SIGNALS = (
    "quiz_telegram", "archived_subject", "old_proof_consumed", "unproven_tg",
    "current_oidc_snapshot", "active_verified_email",
)
RESERVATION_TTL = 600


def _valid_email(row):
    # Same normalization and header restrictions as miniapp_self_link._address.
    value = str(row["email"] or "").strip().casefold()
    return (value == row["email_normalized"] and len(value) <= 254
            and value.isprintable() and not any(ch in value for ch in '<>,:;()[]"\\')
            and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value) is not None)


def _valid_tg(value):
    return (isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,15}", value)
            is not None and int(value) < 2**52)


def _snapshot(row):
    # Must match the projection in app/miniapp_self_link.py exactly.
    fields = ("id", "client_id", "session_version", "email_verified_at",
              "email_normalized", "telegram_user_id", "telegram_id", "app_user_id")
    return hashlib.sha256(json.dumps([row[k] for k in fields]).encode()).hexdigest()


def _targets(client, account, tg=None):
    yield "client", client
    yield "account", account
    if tg:
        yield "telegram", tg


def _aggregate(db, now):
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def optional(table, sql):
        return db.execute(sql) if table in tables else ()

    accounts = db.execute("""
        SELECT a.id, a.client_id, a.session_version, a.is_active, a.email,
               a.email_normalized, a.email_verified_at, c.id AS found_client,
               c.telegram_user_id, c.telegram_id, c.app_user_id
          FROM member_accounts a LEFT JOIN clients c ON c.id=a.client_id
    """).fetchall()
    emails = Counter(r["email_normalized"] for r in accounts)
    clients = Counter(r["client_id"] for r in accounts)
    owners = defaultdict(set)
    unregistered = 0
    for client, primary, legacy in db.execute("SELECT id,telegram_user_id,telegram_id FROM clients"):
        unregistered += client not in clients
        for tg in (primary, legacy):
            if tg:
                owners[tg].add(client)

    # Ignore event payloads, names, credentials, phone numbers and user agents.
    quiz = {r[0] for r in optional("quiz_attempts",
            "SELECT client_id FROM quiz_attempts WHERE identity_method='telegram'")}
    archived = {r[0] for r in optional("telegram_legacy_identity_archive",
                "SELECT client_id FROM telegram_legacy_identity_archive")}
    consumed = set(map(tuple, optional("miniapp_link_proofs",
        "SELECT client_id,account_id FROM miniapp_link_proofs WHERE consumed_at IS NOT NULL")))
    evidence = set(map(tuple, optional("miniapp_self_telegram", """
        SELECT client_id,account_id,telegram_id,snapshot FROM miniapp_self_telegram
         WHERE verified_at>0
    """)))
    bindings = set()
    for table in ("miniapp_native_bindings", "miniapp_native_revocations"):
        for client, account in optional(table, f"SELECT client_id,account_id FROM {table}"):
            bindings.update(_targets(client, account))
    phones = set()
    for client, account, tg in optional("miniapp_phone_receipts",
            "SELECT client_id,account_id,telegram_id FROM miniapp_phone_receipts"):
        phones.update(_targets(client, account, tg))

    links = defaultdict(set)
    for client, account, tg, created, confirmed in optional("miniapp_self_links", """
            SELECT client_id,account_id,telegram_id,created,confirmed FROM miniapp_self_links
    """):
        if confirmed is None and created <= now - RESERVATION_TTL:
            continue
        category = "reserved" if confirmed is None else "self_confirmed"
        for key in _targets(client, account, tg):
            links[key].add((client, account, tg, category))

    def classify(row, keys, tg, proven):
        client, account = row["client_id"], row["id"]
        legacy = row["telegram_id"]
        if row["is_active"] != 1:
            return "inactive"
        if not str(row["email_verified_at"] or "").strip():
            return "unverified_email"
        if not _valid_email(row):
            return "invalid_email"
        if (row["found_client"] is None or clients[client] != 1
                or emails[row["email_normalized"]] != 1 or row["app_user_id"] not in (None, "")
                or not isinstance(row["session_version"], int) or row["session_version"] < 1
                or (legacy and legacy != tg)
                or (tg and (not _valid_tg(tg) or owners[tg] != {client}))):
            return "conflict"
        if bindings.intersection(keys):
            return "legacy_binding"
        matches = set().union(*(links.get(k, ()) for k in keys))
        if matches:
            if len(matches) != 1:
                return "conflict"
            lc, la, lt, category = matches.pop()
            if (lc, la) != (client, account) or (tg and tg != lt):
                return "conflict"
            return category
        if phones.intersection(keys):
            return "legacy_receipt_review"
        if not tg:
            return "email_only"
        return "auto_candidate" if proven else "email_matching_tg"

    categories = dict.fromkeys(CATEGORIES, 0)
    signals = dict.fromkeys(SIGNALS, 0)
    for row in accounts:
        client, account = row["client_id"], row["id"]
        tg = row["telegram_user_id"] or None
        proven = bool(tg and _valid_tg(tg)
                      and (client, account, tg, _snapshot(row)) in evidence)
        signals["quiz_telegram"] += client in quiz
        signals["archived_subject"] += client in archived
        signals["old_proof_consumed"] += (client, account) in consumed
        signals["unproven_tg"] += bool(tg and not proven)
        signals["current_oidc_snapshot"] += proven
        signals["active_verified_email"] += bool(
            row["is_active"] == 1 and str(row["email_verified_at"] or "").strip() and _valid_email(row)
        )
        keys = set(_targets(client, account, tg))
        categories[classify(row, keys, tg, proven)] += 1
    return {"accounts": len(accounts), "clients_without_account": unregistered,
            "categories": categories, "signals": signals}


def inspect_copy(path, *, now=None):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("invalid_snapshot")
    path = path.resolve(strict=True)
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            raise ValueError("invalid_snapshot")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("BEGIN")
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("invalid_snapshot")
        return _aggregate(db, int(time.time()) if now is None else now)


def main(args):
    try:
        if len(args) != 1:
            raise ValueError("invalid_snapshot")
        result = inspect_copy(args[0])
    except (OSError, sqlite3.Error, TypeError, ValueError, RuntimeError, OverflowError):
        print(json.dumps({"error": "invalid_snapshot"}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
