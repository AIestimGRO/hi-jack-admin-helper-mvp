"""Short-lived login proof and owner consent. Only CONTROL can complete a link.

The bearer stays at the MCP boundary. The Telegram credential stays at the
CONTROL boundary. Both adapters share the existing OPS database.
"""
import hmac
import os
import json
import re
import secrets
import time

from .agent_runtime import hash_value
from .owner_core import CoreRejected

SCOPE = "mission:read"
WINDOW = 300
READ = (SCOPE, "knowledge:read", "tasks:read", "club:read", "supply:read", "finance:read")
WRITE = ("mission:create", "mission:clarify", "mission:decide", "mission:approve",
         "rating:prepare", "rating:publish", "supply:refresh")
QUIZ = ("quiz:preview", "quiz:publish")
PROFILES = {"quiz": READ + WRITE + QUIZ, "link": (SCOPE,), "basic": (SCOPE,), "club": READ,
            "operate": READ + WRITE, "revoke": (SCOPE,)}


def grant(op):
    if op not in PROFILES:
        conflict()
    return " ".join(PROFILES[op])


def prior_hash(current, operation):
    return hash_value([current["id"], current["version"], current["scopes"], operation, grant(operation)])



def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS owner_link_pending(
        owner_id INTEGER PRIMARY KEY, operation TEXT NOT NULL, identity_hash TEXT NOT NULL,
        audience_hash TEXT NOT NULL, nonce TEXT NOT NULL, proof_hash TEXT NOT NULL,
        code_hash TEXT NOT NULL, issued INTEGER NOT NULL, expires INTEGER NOT NULL,
        proof_end INTEGER NOT NULL, session_hash TEXT, ticket_hash TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS owner_link_audit(
        binding_id INTEGER NOT NULL, version INTEGER NOT NULL, owner_id INTEGER NOT NULL,
        operation TEXT NOT NULL, scope TEXT NOT NULL, identity_hash TEXT NOT NULL,
        audience_hash TEXT NOT NULL, session_hash TEXT NOT NULL UNIQUE,
        ticket_hash TEXT NOT NULL UNIQUE, confirmed INTEGER NOT NULL,
        PRIMARY KEY(binding_id,version))""")


def audience(identity):
    return hash_value([identity.client, identity.resource])


def check_binding(db, row, identity, scope):
    """New links are locked to the exact OAuth client/resource and grant."""
    # Pre-existing out-of-band bindings retain their contract. A new link
    # never falls back to that path, even if its audit receipt is lost.
    managed = "pairing_audience" in row.keys() and row["pairing_audience"] is not None
    if managed or db.execute("SELECT 1 FROM owner_link_audit WHERE binding_id=?", (row["id"],)).fetchone():
        current = binding(db, row["owner_id"])
        if (not current or current["id"] != row["id"] or current["audience_hash"] != audience(identity)
                or scope not in identity.scopes or "jack:connect" not in identity.scopes
                or (scope in WRITE + QUIZ and identity.expires - identity.issued > 900)
                or not identity.issued <= time.time() < identity.expires):
            raise CoreRejected("scope_denied")


def conflict():
    raise CoreRejected("pairing_unavailable")


def binding(db, owner):
    rows = db.execute("""SELECT * FROM owner_adapter_bindings
        WHERE channel='chatgpt' AND owner_id=? LIMIT 2""", (owner,)).fetchall()
    if len(rows) > 1:
        conflict()
    if not rows:
        if db.execute("SELECT 1 FROM owner_link_audit WHERE owner_id=?", (owner,)).fetchone():
            conflict()
        return None
    row = rows[0]
    latest = db.execute("""SELECT * FROM owner_link_audit WHERE binding_id=?
        ORDER BY version DESC LIMIT 1""", (row["id"],)).fetchone()
    first = db.execute("SELECT * FROM owner_link_audit WHERE binding_id=? AND version=1",
                       (row["id"],)).fetchone()
    if (not latest or not first or first["operation"] != "link" or first["scope"] != SCOPE
            or first["identity_hash"] != row["identity_hash"] or first["owner_id"] != owner
            or first["audience_hash"] != latest["audience_hash"] or latest["identity_hash"] != row["identity_hash"]
            or "pairing_audience" not in row.keys() or row["pairing_audience"] != latest["audience_hash"]
            or latest["owner_id"] != owner or latest["version"] != row["version"]
            or bool(row["active"]) != (latest["operation"] != "revoke")
            or (row["version"] == 1) != (latest["operation"] == "link")
            or latest["scope"] != grant(latest["operation"])
            or row["scopes"] != json.dumps(PROFILES[latest["operation"]])):
        conflict()
    return dict(row, audience_hash=latest["audience_hash"])


def fingerprint(key, target):
    return hash_value(["chatgpt", key, target, SCOPE])[:16].upper()


def status(row):
    if row is None:
        return {"state": "unlinked"}
    return {"state": "active" if row["active"] else "revoked",
            "fingerprint": fingerprint(row["identity_hash"], row["audience_hash"]),
            "scope": " ".join(json.loads(row["scopes"])), "version": row["version"]}


def pending(db, owner):
    return db.execute("SELECT * FROM owner_link_pending WHERE owner_id=?", (owner,)).fetchone()


def challenge(core, credential, *, operation="link"):
    """Record a verified login attempt only. Never grant, renew or replace a binding."""
    identity, key = core._identity(credential)
    owner, db = core.s.owner_user_id, core.db
    target = audience(identity)
    with db:
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        if (identity.channel != "chatgpt" or not identity.client or not identity.resource
                or SCOPE not in identity.scopes or "jack:connect" not in identity.scopes
                or not identity.issued <= now < identity.expires
                or identity.expires - identity.issued > 900
                or operation not in ("link", "operate", "quiz")):
            conflict()
        current = binding(db, owner)
        if operation == "quiz" and (
                os.getenv("HJOPS_OWNER_QUIZ_ENABLED") != "true" or os.getenv("HJOPS_OWNER_MCP_WRITES") != "true"
                or not current or current["scopes"] != json.dumps(PROFILES["operate"])):
            conflict()
        if operation == "link":
            if current or db.execute(
                    "SELECT 1 FROM owner_adapter_bindings WHERE identity_hash=?", (key,)).fetchone():
                conflict()
            proof = hash_value(["owner-link", credential])
        else:
            if (not current or not current["active"] or current["identity_hash"] != key
                    or current["audience_hash"] != target
                    or not set(PROFILES[operation]) <= identity.scopes
                    or current["scopes"] == json.dumps(PROFILES[operation])):
                conflict()
            proof = prior_hash(current, operation) + "." + hash_value(["owner-"+operation, credential])
        row = pending(db, owner)
        if row and row["expires"] <= now:
            if row["proof_hash"] == proof:
                conflict()  # A timed-out proof cannot mint another request.
            db.execute("DELETE FROM owner_link_pending WHERE owner_id=?", (owner,))
            row = None
        if row and (row["identity_hash"] != key or row["audience_hash"] != target
                    or row["operation"] != operation or row["proof_hash"] != proof or row["issued"] > now):
            conflict()
        nonce = row["nonce"] if row else secrets.token_hex(24)
        # Repeated delivery of the same verified login returns the same comparison
        # code without storing the code, bearer, subject or an extra signing key.
        code = hash_value(["compare", nonce, credential])[:16].upper()
        expires = min(now + WINDOW, identity.expires)
        if not row:
            db.execute("""INSERT INTO owner_link_pending
                (owner_id,operation,identity_hash,audience_hash,nonce,proof_hash,code_hash,issued,expires,proof_end)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                       (owner, operation, key, target, nonce, proof, hash_value(code), now, expires, identity.expires))
        return {"state": "owner_confirmation_required", "code": code, "scope": grant(operation),
                "fingerprint": fingerprint(key, target), "expires": row["expires"] if row else expires}


def preview_digest(row, session, ticket):
    return hash_value([row[k] for k in ("owner_id", "operation", "identity_hash", "audience_hash",
                                        "nonce", "proof_hash", "issued", "expires", "proof_end")]
                      + [session, grant(row["operation"]), ticket])


def valid_request(row, current, now):
    if not row or not row["issued"] <= now < min(row["expires"], row["proof_end"]):
        conflict()
    if row["operation"] == "quiz" and (
            os.getenv("HJOPS_OWNER_QUIZ_ENABLED") != "true" or os.getenv("HJOPS_OWNER_MCP_WRITES") != "true"
            or not current or current["scopes"] != json.dumps(PROFILES["operate"])):
        conflict()
    if row["operation"] == "link":
        if current:
            conflict()
    elif (row["operation"] not in PROFILES or not current or current["active"] != 1
          or current["identity_hash"] != row["identity_hash"]
          or row["proof_hash"].split(".")[0] != prior_hash(current, row["operation"])
          or current["audience_hash"] != row["audience_hash"]):
        conflict()


def decide(db, owner, session, stamp, body):
    """Called only after signed owner authentication, exact Origin and JSON checks."""
    from .owner_core import schema as core_schema
    core_schema(db)
    with db:
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        if not 0 <= now - stamp < WINDOW:
            conflict()
        current = binding(db, owner)
        row = pending(db, owner)
        if body == {"action": "status"}:
            state = status(current)
            if (row and current and current["active"] and row["operation"] == "operate"
                    and row["issued"] <= now < min(row["expires"], row["proof_end"])):
                state["operator_pending"] = True
            return state
        prior = db.execute("SELECT * FROM owner_link_audit WHERE session_hash=?", (session,)).fetchone()
        if body.get("action") == "confirm":
            ticket = body.get("ticket")
            op = body.get("operation")
            if (set(body) != {"action", "operation", "ticket"} or not isinstance(op, str) or op not in PROFILES
                    or not isinstance(ticket, str) or not re.fullmatch("[0-9a-f]{64}", ticket)):
                conflict()
            digest = hash_value([op, ticket])
            if prior:
                if (prior["operation"] != op or not hmac.compare_digest(prior["ticket_hash"], digest)
                        or not current or current["id"] != prior["binding_id"]
                        or current["version"] != prior["version"]):
                    conflict()
                return status(current)
            valid_request(row, current, now)
            if (row["operation"] != op or row["session_hash"] != session
                    or not hmac.compare_digest(row["ticket_hash"] or "", preview_digest(row, session, ticket))):
                conflict()
            key = row["identity_hash"]
            if op == "link":
                if db.execute("SELECT 1 FROM owner_adapter_bindings WHERE identity_hash=?", (key,)).fetchone():
                    conflict()
                # Serialize the additive migration with the first confirmed link.
                # A failed receipt rolls back the column and the row together.
                if "pairing_audience" not in {r[1] for r in db.execute("PRAGMA table_info(owner_adapter_bindings)")}:
                    db.execute("ALTER TABLE owner_adapter_bindings ADD COLUMN pairing_audience TEXT")
                bid = db.execute("""INSERT INTO owner_adapter_bindings
                    (identity_hash,channel,owner_id,scopes,active,version,pairing_audience)
                    VALUES(?,'chatgpt',?,?,1,1,?)""",
                                 (key, owner, json.dumps([SCOPE]), row["audience_hash"])).lastrowid
                version = 1
            else:
                bid, version = current["id"], current["version"] + 1
                if db.execute("""UPDATE owner_adapter_bindings SET active=?,version=?,scopes=?
                    WHERE id=? AND owner_id=? AND active=1 AND version=? AND identity_hash=?""",
                              (int(op != "revoke"), version, json.dumps(PROFILES[op]),
                               bid, owner, current["version"], key)).rowcount != 1:
                    conflict()
            db.execute("""INSERT INTO owner_link_audit
                (binding_id,version,owner_id,operation,scope,identity_hash,audience_hash,session_hash,ticket_hash,confirmed)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                       (bid, version, owner, op, grant(op), key, row["audience_hash"], session, digest, now))
            db.execute("DELETE FROM owner_link_pending WHERE owner_id=?", (owner,))
            return status(binding(db, owner))

        if prior:
            conflict()
        action = body.get("action")
        if set(body) == {"action"} and action in ("preview-revoke", "preview-club", "preview-basic"):
            op = action.removeprefix("preview-")
            if (not current or current["active"] != 1
                    or (op != "revoke" and current["scopes"] == json.dumps(PROFILES[op]))):
                conflict()
            # Revocation must always be possible, even with an outstanding upgrade.
            # The same session can also cancel its own unconfirmed preview.
            if row and row["expires"] > now and op != "revoke" and row["session_hash"] != session:
                conflict()
            db.execute("DELETE FROM owner_link_pending WHERE owner_id=?", (owner,))
            db.execute("""INSERT INTO owner_link_pending
                (owner_id,operation,identity_hash,audience_hash,nonce,proof_hash,code_hash,issued,expires,proof_end)
                VALUES(?,?,?,?,?,?,'',?,?,?)""",
                       (owner, op, current["identity_hash"], current["audience_hash"],
                        secrets.token_hex(24), prior_hash(current, op), now, stamp + WINDOW, stamp + WINDOW))
            row = pending(db, owner)
        else:
            code = body.get("code")
            if (set(body) != {"action", "code"} or action not in ("preview", "preview-operate", "preview-quiz")
                    or not isinstance(code, str) or not re.fullmatch("[A-F0-9]{16}", code)
                    or not row or row["operation"] != ("link" if action == "preview" else action.removeprefix("preview-"))
                    or not hmac.compare_digest(hash_value(code), row["code_hash"])):
                conflict()
        valid_request(row, current, now)
        if row["session_hash"] and row["session_hash"] != session:
            conflict()
        ticket = secrets.token_hex(32)
        db.execute("""UPDATE owner_link_pending SET session_hash=?, ticket_hash=? WHERE owner_id=?""",
                   (session, preview_digest(row, session, ticket), owner))
        return {"operation": row["operation"], "scope": grant(row["operation"]), "ticket": ticket,
                "fingerprint": fingerprint(row["identity_hash"], row["audience_hash"]),
                "expires": min(row["expires"], stamp + WINDOW)}
