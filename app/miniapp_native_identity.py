"""Server-only native identity and persistent browser binding.

No member-session issuance, contact matching, wallet or client writes. The
request-scope marker is a Python object, never an HTTP header. Only the
authenticated internal bridge constructs it.
"""
import hmac
import os
import re
import sqlite3
import uuid
from dataclasses import dataclass
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from app import miniapp_browser_link as proof
from app.db import transaction


PREFIX="/api/miniapp-bridge/v3"
ACTIVATE=PREFIX+"/activate"
PLAY=PREFIX+"/play"
REVOKE=PREFIX+"/revoke"
VAULT=PREFIX+"/vault"
SELF_LINK=PREFIX+"/self-link"
NATIVE_PATHS={SELF_LINK,ACTIVATE,PLAY,REVOKE,VAULT,PREFIX+"/rank-evidence",PREFIX+"/member-summary",PREFIX+"/growth-summary",PREFIX+"/leaderboard",PREFIX+"/loyalty"}
_SCOPE="hj.native.principal"
_MARKER=object()


def unavailable():
    return HTTPException(404,"mapping_unavailable")


def machine_auth(request):
    token=os.getenv("HJC_MINIAPP_NATIVE_TOKEN","")
    instance=os.getenv("HJC_MINIAPP_BRIDGE_INSTANCE","")
    hosts={h.strip().lower() for h in os.getenv("HJC_MINIAPP_BRIDGE_HOSTS","").split(",") if h.strip()}
    if (os.getenv("HJC_MINIAPP_NATIVE_ENABLED")!="true" or os.getenv("HJC_MINIAPP_BRIDGE_ENABLED")!="true"
        or len(token)<32 or token in {os.getenv(k,"") for k in ("HJC_MINIAPP_BRIDGE_TOKEN","HJC_MINIAPP_LINK_TOKEN","HJC_MINIAPP_BROWSER_LINK_TOKEN")}
        or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}",instance) or request.url.hostname not in hosts):
        raise HTTPException(404,"not_found")
    if not hmac.compare_digest(request.headers.get("authorization","").encode(),("Bearer "+token).encode()):
        raise HTTPException(401,"unauthorized")
    return instance


class Activation(BaseModel):
    model_config=ConfigDict(extra="forbid")
    binding_id:uuid.UUID
    identity_id:uuid.UUID
    proof_id:uuid.UUID
    client_id:int=Field(strict=True,gt=0,le=2**63-1)
    source_account_id:int=Field(strict=True,gt=0,le=2**63-1)
    source_instance:str=Field(pattern=r"^[A-Za-z0-9_-]{16,80}$")
    target_digest:str=Field(pattern=r"^[0-9a-f]{64}$")


class Principal(BaseModel):
    model_config=ConfigDict(extra="forbid",frozen=True)
    identity_id:uuid.UUID
    source_instance:str=Field(pattern=r"^[A-Za-z0-9_-]{16,80}$")
    client_id:int=Field(strict=True,gt=0,le=2**63-1)
    telegram_id:str|None=Field(default=None,pattern=r"^[1-9][0-9]{0,15}$")
    self_proof_id:uuid.UUID|None=None
    phone_proof_id:uuid.UUID|None=None
    phone_tag:str|None=Field(default=None,pattern=r"^[a-f0-9]{64}$")
    binding_id:uuid.UUID|None=None
    source_account_id:int|None=Field(default=None,strict=True,gt=0,le=2**63-1)


def _schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS miniapp_native_bindings(
        id TEXT PRIMARY KEY,identity_id TEXT NOT NULL UNIQUE,
        proof_id TEXT NOT NULL UNIQUE, target_digest TEXT NOT NULL, source_instance TEXT NOT NULL,
        client_id INTEGER NOT NULL UNIQUE, account_id INTEGER NOT NULL UNIQUE,
        session_version INTEGER NOT NULL,email_verified_at TEXT NOT NULL,
        created_at INTEGER NOT NULL, revoked_at INTEGER
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS miniapp_native_revocations(
        binding_id TEXT PRIMARY KEY,identity_id TEXT NOT NULL,proof_id TEXT NOT NULL,
        source_instance TEXT NOT NULL,client_id INTEGER NOT NULL,account_id INTEGER NOT NULL,
        target_digest TEXT NOT NULL,revoked_at INTEGER NOT NULL
    )""")


def _browser_member(conn, row):
    member=conn.execute("""SELECT a.*,c.first_name,c.nickname,c.username,c.telegram_user_id,
            c.telegram_id,c.app_user_id,c.phone_raw,c.phone_full,c.phone_local
        FROM member_accounts a JOIN clients c ON c.id=a.client_id
        WHERE a.id=? AND a.client_id=? AND a.is_active=1
        AND a.email_verified_at=? AND a.email_verified_at<>'' AND a.session_version=?""",
        (row["account_id"],row["client_id"],row["email_verified_at"],row["session_version"])).fetchone()
    if not member or member["telegram_user_id"] or member["telegram_id"] or member["app_user_id"]:
        raise unavailable()
    return member


def _receipt(row):
    return {"schema_version":3,"binding_id":row["id"],"identity_id":row["identity_id"],
        "source_instance":row["source_instance"],"client_id":row["client_id"],"source_account_id":row["account_id"]}


def activate(db_path, q):
    if os.getenv("HJC_MINIAPP_NATIVE_BROWSER_BINDING_ENABLED")!="true":
        raise unavailable()
    proof._scope(q.source_instance,q.target_digest)
    with transaction(db_path) as conn:
        _schema(conn)
        from app import miniapp_self_link
        if miniapp_self_link.confirmed(conn,q.identity_id,q.client_id):
            raise unavailable()
        if conn.execute("SELECT 1 FROM miniapp_native_revocations WHERE binding_id=? OR proof_id=?",(str(q.binding_id),str(q.proof_id))).fetchone():
            raise unavailable()
        row=conn.execute("SELECT * FROM miniapp_native_bindings WHERE id=?",(str(q.binding_id),)).fetchone()
        if row:
            if (row["identity_id"],row["proof_id"],row["client_id"],row["account_id"],row["source_instance"],row["target_digest"],row["revoked_at"])!=(
                str(q.identity_id),str(q.proof_id),q.client_id,q.source_account_id,q.source_instance,q.target_digest,None):
                raise unavailable()
            _browser_member(conn,row)
            # Exact retry only, even after the original proof expires. No new
            # mapping is made; the binding retains the exact target digest.
            return _receipt(row)
        try:
            p=conn.execute("SELECT * FROM miniapp_browser_link_proofs WHERE id=?",(str(q.proof_id),)).fetchone()
        except sqlite3.Error:
            raise unavailable() from None
        if (not p or p["consumed_at"] is None or p["consumed_at"]+proof.REVIEW_TTL<=proof._now()
            or p["source_instance"]!=q.source_instance or p["client_id"]!=q.client_id
            or p["account_id"]!=q.source_account_id or not hmac.compare_digest(p["target_digest"],q.target_digest)
            or not proof._valid_source(conn,p) or p["telegram_snapshot"] or p["legacy_telegram_snapshot"] or p["app_user_snapshot"]):
            raise unavailable()
        try:
            conn.execute("""INSERT INTO miniapp_native_bindings(id,identity_id,proof_id,target_digest,source_instance,client_id,
                account_id,session_version,email_verified_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (str(q.binding_id),str(q.identity_id),str(q.proof_id),q.target_digest,q.source_instance,q.client_id,q.source_account_id,
                 p["session_version"],p["email_verified_at"],proof._now()))
        except sqlite3.IntegrityError:
            raise unavailable() from None
        row=conn.execute("SELECT * FROM miniapp_native_bindings WHERE id=?",(str(q.binding_id),)).fetchone()
        return _receipt(row)


def member(conn, q):
    """Revalidate exact source member on every operation; no fallback lookup."""
    from app import miniapp_self_link
    if q.self_proof_id is not None:
        return miniapp_self_link.member(conn,q)
    if miniapp_self_link.confirmed(conn,q.identity_id,q.client_id):
        raise unavailable()
    if q.phone_proof_id is not None or q.phone_tag is not None:
        if q.binding_id is not None or q.source_account_id is not None:
            raise unavailable()
        from app import miniapp_phone
        return miniapp_phone.member(conn,q,q.phone_proof_id)
    if q.binding_id is not None:
        if q.telegram_id is not None or q.source_account_id is None or os.getenv("HJC_MINIAPP_NATIVE_BROWSER_BINDING_ENABLED")!="true":
            raise unavailable()
        try:
            row=conn.execute("""SELECT * FROM miniapp_native_bindings WHERE id=? AND identity_id=? AND
                source_instance=? AND client_id=? AND account_id=? AND revoked_at IS NULL""",
                (str(q.binding_id),str(q.identity_id),q.source_instance,q.client_id,q.source_account_id)).fetchone()
        except sqlite3.Error:
            raise unavailable() from None
        if not row:
            raise unavailable()
        return _browser_member(conn,row)
    if q.source_account_id is not None or not q.telegram_id:
        raise unavailable()
    rows=conn.execute("""SELECT a.*,c.first_name,c.nickname,c.username,c.telegram_user_id,
            c.telegram_id,c.app_user_id,c.phone_raw,c.phone_full,c.phone_local
        FROM clients c JOIN member_accounts a ON a.client_id=c.id
        WHERE c.telegram_user_id=? AND a.is_active=1 AND a.email_verified_at<>''""",(q.telegram_id,)).fetchall()
    if (len(rows)!=1 or rows[0]["client_id"]!=q.client_id
        or (rows[0]["telegram_id"] and str(rows[0]["telegram_id"])!=q.telegram_id)
        or conn.execute("SELECT COUNT(*) FROM clients WHERE telegram_user_id=? OR telegram_id=?",(q.telegram_id,q.telegram_id)).fetchone()[0]!=1):
        raise unavailable()
    # Never bypass a previously activated browser binding by adding a TG alias.
    exists=conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='miniapp_native_bindings'").fetchone()
    if exists and conn.execute("SELECT 1 FROM miniapp_native_bindings WHERE client_id=?",(q.client_id,)).fetchone():
        raise unavailable()
    return rows[0]


@dataclass(frozen=True)
class Delegation:
    principal:Principal
    campaign:str
    version:int
    attempt_id:int|None=None


def install_scope(scope, value):
    scope[_SCOPE]=(_MARKER,value)


def delegated(request):
    marker=request.scope.get(_SCOPE)
    return marker[1] if isinstance(marker,tuple) and len(marker)==2 and marker[0] is _MARKER and isinstance(marker[1],Delegation) else None


def campaign(conn,d):
    row=conn.execute("""SELECT qc.* FROM quiz_campaigns qc JOIN jackside_issues j ON j.campaign_code=qc.code
        WHERE qc.code=? AND qc.campaign_type='daily_414' AND qc.is_active=1
          AND qc.archived_at IS NULL AND qc.deleted_at IS NULL AND j.status<>'draft'""",(d.campaign,)).fetchone()
    if not row or int(row["current_version"] or 1)!=d.version:
        raise HTTPException(409,"release_changed")
    return row


def verify(conn,d):
    account=member(conn,d.principal)
    campaign(conn,d)
    return account


def attempt(conn,d):
    verify(conn,d)
    if d.attempt_id is None:
        raise unavailable()
    row=conn.execute("""SELECT * FROM quiz_attempts WHERE id=? AND client_id=? AND campaign_code=? AND campaign_version=?""",
        (d.attempt_id,d.principal.client_id,d.campaign,d.version)).fetchone()
    if not row:
        raise unavailable()
    return row


def revoke(db_path,q):
    """Exact permanent tombstone, including when activation has not yet arrived."""
    if os.getenv("HJC_MINIAPP_NATIVE_BROWSER_BINDING_ENABLED")!="true":
        raise unavailable()
    proof._scope(q.source_instance,q.target_digest)
    payload=(str(q.identity_id),str(q.proof_id),q.source_instance,q.client_id,q.source_account_id,q.target_digest)
    with transaction(db_path) as conn:
        _schema(conn)
        existing=conn.execute("SELECT * FROM miniapp_native_revocations WHERE binding_id=?",(str(q.binding_id),)).fetchone()
        fields=("identity_id","proof_id","source_instance","client_id","account_id","target_digest")
        if existing and tuple(existing[k] for k in fields)!=payload:
            raise unavailable()
        if not existing:
            binding=conn.execute("SELECT * FROM miniapp_native_bindings WHERE id=?",(str(q.binding_id),)).fetchone()
            if binding:
                if tuple(binding[k] for k in fields)!=payload:
                    raise unavailable()
            else:
                try:
                    p=conn.execute("SELECT * FROM miniapp_browser_link_proofs WHERE id=?",(str(q.proof_id),)).fetchone()
                except sqlite3.Error:
                    raise unavailable() from None
                if (not p or p["consumed_at"] is None or
                    (p["source_instance"],p["client_id"],p["account_id"],p["target_digest"])!=payload[2:]):
                    raise unavailable()
            conn.execute("""INSERT INTO miniapp_native_revocations(binding_id,identity_id,proof_id,source_instance,
                client_id,account_id,target_digest,revoked_at) VALUES(?,?,?,?,?,?,?,?)""",
                (str(q.binding_id),*payload,proof._now()))
        conn.execute("UPDATE miniapp_native_bindings SET revoked_at=COALESCE(revoked_at,?) WHERE id=?",
            (proof._now(),str(q.binding_id)))
    return {"schema_version":3,"binding_id":str(q.binding_id),"identity_id":str(q.identity_id),
        "source_instance":q.source_instance,"client_id":q.client_id,"source_account_id":q.source_account_id,"revoked":True}
