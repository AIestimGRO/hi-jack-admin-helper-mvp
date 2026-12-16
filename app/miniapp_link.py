"""Explicit dual-account proof, never account creation, merge or login.

Native JACKSIDE session authorizes a short-lived high-entropy code. A distinct
machine credential redeems it for a matching authenticated Mini App TG ID.
The receiving service must separately approve the resulting link.
"""
import hashlib
import hmac
import html
import os
import re
import secrets
import sqlite3
import uuid
from datetime import datetime,timezone
from contextlib import closing
from urllib.parse import urlsplit

from fastapi import HTTPException,Request,Form
from fastapi.responses import HTMLResponse
from pydantic import BaseModel,ConfigDict,Field

from app.db import transaction,connect
from app import miniapp_phone as phone
from app.services.member_accounts import MEMBER_COOKIE_NAME,authenticated_member

CODE=re.compile(r"[A-Za-z0-9_-]{43}",re.ASCII)
INSTANCE=re.compile(r"[A-Za-z0-9_-]{16,80}",re.ASCII)
PAGE="/account/miniapp-link"
PREFIX="/api/miniapp-bridge/v1"
TTL=300
REVIEW_TTL=86400


def config():
    if os.getenv("HJC_MINIAPP_LINK_ENABLED")!="true":
        return None
    token=os.getenv("HJC_MINIAPP_LINK_TOKEN","")
    instance=os.getenv("HJC_MINIAPP_BRIDGE_INSTANCE","")
    origin=os.getenv("HJC_MINIAPP_LINK_MEMBER_ORIGIN","")
    hosts={h.strip().lower() for h in os.getenv("HJC_MINIAPP_BRIDGE_HOSTS","").split(",") if h.strip()}
    try:
        p=urlsplit(origin)
        if p.scheme!="https" or not p.hostname or p.path or p.query or p.fragment or p.username or p.password:
            return None
    except ValueError:
        return None
    if len(token)<32 or token==os.getenv("HJC_MINIAPP_BRIDGE_TOKEN","") or not INSTANCE.fullmatch(instance) or not hosts:
        return None
    return token,instance,origin,hosts


def machine_auth(request):
    cfg=config()
    if not cfg or request.url.hostname not in cfg[3]:
        raise HTTPException(404,"not_found")
    if not hmac.compare_digest(request.headers.get("authorization","").encode(),("Bearer "+cfg[0]).encode()):
        raise HTTPException(401,"unauthorized")
    return cfg[1]


def _now():
    return int(datetime.now(timezone.utc).timestamp())


def _digest(code):
    if not isinstance(code,str) or not CODE.fullmatch(code):
        raise HTTPException(404,"proof_unavailable")
    return hashlib.sha256(code.encode("ascii")).hexdigest()


def _schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS miniapp_link_proofs (
        id TEXT PRIMARY KEY, code_digest TEXT NOT NULL UNIQUE,
        client_id INTEGER NOT NULL, account_id INTEGER NOT NULL, session_id INTEGER NOT NULL,
        session_version INTEGER NOT NULL, telegram_id TEXT NOT NULL, source_instance TEXT NOT NULL,
        created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, consumed_at INTEGER
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_miniapp_link_account ON miniapp_link_proofs(account_id,created_at)")


def _valid_source(conn,row,now,query=None,*,consume=False):
    if row["telegram_id"].startswith("phone:"):
        return phone.validate(conn,row,query,consume=consume)
    if query and row["telegram_id"]!=query.telegram_id:
        return False
    # Recheck exact account/session/client; a historical Telegram field alone
    # never constitutes ownership proof.
    match=conn.execute("""SELECT a.id FROM member_accounts a
        JOIN member_sessions s ON s.account_id=a.id JOIN clients c ON c.id=a.client_id
        WHERE a.id=? AND a.client_id=? AND a.is_active=1 AND a.email_verified_at<>''
        AND a.session_version=? AND s.id=? AND s.session_version=a.session_version
        AND s.revoked_at IS NULL AND julianday(s.expires_at)>julianday('now')
        AND c.telegram_user_id=?""",(row["account_id"],row["client_id"],row["session_version"],
            row["session_id"],row["telegram_id"])).fetchone()
    count=conn.execute("SELECT COUNT(*) FROM clients WHERE telegram_user_id=?",(row["telegram_id"],)).fetchone()[0]
    return bool(match and count==1)


def issue(db_path,settings,member_token):
    cfg=config()
    if not cfg or not settings.member_portal_enabled or not settings.secure_cookie:
        raise HTTPException(404,"not_found")
    now=_now()
    with transaction(db_path) as conn:
        member=authenticated_member(conn,secret_key=settings.secret_key,token=member_token,touch=False)
        if not member or not member["email_verified_at"]:
            raise HTTPException(403,"member_required")
        session=conn.execute("SELECT created_at FROM member_sessions WHERE id=?",(member["member_session_id"],)).fetchone()
        try:
            created=datetime.fromisoformat(session["created_at"].replace("Z","+00:00"))
            if created.tzinfo is None:
                created=created.replace(tzinfo=timezone.utc)
            fresh=0<=now-int(created.timestamp())<=300
        except (ValueError,TypeError,KeyError):
            fresh=False
        if not fresh:
            raise HTTPException(403,"recent_member_login_required")
        tg=str(member["telegram_user_id"] or "")
        if not tg and phone.enabled():
            tg=phone.issue_marker(conn,member)
        elif not re.fullmatch(r"[1-9][0-9]{0,15}",tg):
            raise HTTPException(409,"telegram_link_required")
        row={"account_id":int(member["id"]),"client_id":int(member["client_id"]),
            "session_id":int(member["member_session_id"]),"session_version":int(member["session_version"]),
            "telegram_id":tg}
        if not _valid_source(conn,row,now):
            raise HTTPException(409,"mapping_unavailable")
        _schema(conn)
        conn.execute("DELETE FROM miniapp_link_proofs WHERE created_at<?",(now-REVIEW_TTL-TTL,))
        recent=conn.execute("SELECT COUNT(*),MAX(created_at) FROM miniapp_link_proofs WHERE account_id=? AND created_at>=?",
            (row["account_id"],now-600)).fetchone()
        if recent[0]>=3 or (recent[1] is not None and recent[1]>now-30):
            raise HTTPException(429,"try_later")
        # Previous unconsumed codes are invalidated, not previous receipts.
        conn.execute("UPDATE miniapp_link_proofs SET expires_at=? WHERE account_id=? AND consumed_at IS NULL",
            (now,row["account_id"]))
        code=secrets.token_urlsafe(32)
        conn.execute("""INSERT INTO miniapp_link_proofs(id,code_digest,client_id,account_id,session_id,
            session_version,telegram_id,source_instance,created_at,expires_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)""",(str(uuid.uuid4()),_digest(code),row["client_id"],row["account_id"],
            row["session_id"],row["session_version"],tg,cfg[1],now,now+TTL))
        return code


class Redeem(BaseModel):
    model_config=ConfigDict(extra="forbid")
    code:str=Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    phone_tag:str|None=Field(default=None,pattern=r"^[a-f0-9]{64}$")
    telegram_id:str=Field(pattern=r"^[1-9][0-9]{0,15}$")
    source_instance:str=Field(pattern=r"^[A-Za-z0-9_-]{16,80}$")


class Check(BaseModel):
    model_config=ConfigDict(extra="forbid")
    proof_id:uuid.UUID
    client_id:int=Field(strict=True,gt=0,le=2**63-1)
    phone_tag:str|None=Field(default=None,pattern=r"^[a-f0-9]{64}$")
    telegram_id:str=Field(pattern=r"^[1-9][0-9]{0,15}$")
    source_instance:str=Field(pattern=r"^[A-Za-z0-9_-]{16,80}$")


def _receipt(row,query):
    legacy=row["telegram_id"].startswith("phone:")
    return {"schema_version":1,"proof_id":row["id"],"client_id":row["client_id"],
        "telegram_id":query.telegram_id if legacy else row["telegram_id"],"source_instance":row["source_instance"],
        "expires_at":row["consumed_at"]+REVIEW_TTL,**({"method":"phone"} if legacy else {})}


def redeem(db_path,query):
    now=_now()
    with transaction(db_path) as conn:
        _schema(conn)
        row=conn.execute("SELECT * FROM miniapp_link_proofs WHERE code_digest=?",(_digest(query.code),)).fetchone()
        if (not row or row["consumed_at"] is not None or row["expires_at"]<=now or
            row["source_instance"]!=query.source_instance or
            not _valid_source(conn,row,now,query,consume=True)):
            raise HTTPException(404,"proof_unavailable")
        conn.execute("UPDATE miniapp_link_proofs SET consumed_at=? WHERE id=?",(now,row["id"]))
        return _receipt(dict(row,consumed_at=now),query)


def check(db_path,query):
    now=_now()
    with closing(connect(db_path)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        try:
            row=conn.execute("SELECT * FROM miniapp_link_proofs WHERE id=?",(str(query.proof_id),)).fetchone()
        except sqlite3.Error:
            raise HTTPException(404,"proof_unavailable") from None
        if (not row or row["consumed_at"] is None or row["consumed_at"]+REVIEW_TTL<=now or
            row["client_id"]!=query.client_id or row["source_instance"]!=query.source_instance or
            not _valid_source(conn,row,now,query)):
            raise HTTPException(404,"proof_unavailable")
        return _receipt(row,query)


def install_machine_routes(api,db_path):
    @api.post(PREFIX+"/link-redeem")
    def exchange(request:Request,query:Redeem):
        if machine_auth(request)!=query.source_instance:
            raise HTTPException(404,"proof_unavailable")
        return redeem(db_path,query)

    @api.post(PREFIX+"/link-check")
    def verify(request:Request,query:Check):
        if machine_auth(request)!=query.source_instance:
            raise HTTPException(404,"proof_unavailable")
        return check(db_path,query)


def _page(content,status=200):
    return HTMLResponse("<!doctype html><html lang='ru'><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'><title>HI, JACK ID</title><body><main><h1>HI, JACK ID</h1>"+content+"</main></body></html>",status_code=status,
        headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer","X-Frame-Options":"DENY",
                 "Content-Security-Policy":"default-src 'none'; form-action 'self'; frame-ancestors 'none'"})


def install_member_link(app):
    if getattr(app.state,"miniapp_link_installed",False):
        return app
    settings=app.state.settings
    def allowed(request):
        cfg=config()
        return bool(cfg and settings.member_portal_enabled and settings.secure_cookie and
            request.url.hostname==urlsplit(cfg[2]).hostname)

    @app.get(PAGE)
    def link_page(request:Request):
        if not allowed(request):
            raise HTTPException(404,"not_found")
        token=request.cookies.get(MEMBER_COOKIE_NAME,"")
        with closing(connect(settings.db_path)) as conn:
            member=authenticated_member(conn,secret_key=settings.secret_key,token=token,touch=False)
        if not member:
            return _page("<p>Войди в существующий аккаунт JACKSIDE.</p><a href='/account/login?next=%2Faccount%2Fminiapp-link'>Войти</a>",403)
        csrf=secrets.token_urlsafe(32)
        request.session["miniapp_link_csrf"]=csrf
        return _page("<p>Подтверди связь с существующим профилем клуба. Код действует 5 минут, не передавай его другим людям.</p>"
            "<form method='post'><input type='hidden' name='csrf_token' value='"+html.escape(csrf,quote=True)+"'>"
            "<button type='submit'>Получить код связи</button></form><p><a href='/account'>В кабинет</a></p>")

    @app.post(PAGE)
    def link_issue(request:Request,csrf_token:str=Form(...)):
        if not allowed(request):
            raise HTTPException(404,"not_found")
        cfg=config()
        expected=request.session.pop("miniapp_link_csrf","")
        if request.headers.get("origin")!=cfg[2] or not expected or not hmac.compare_digest(expected,csrf_token):
            raise HTTPException(403,"invalid_csrf")
        try:
            code=issue(settings.db_path,settings,request.cookies.get(MEMBER_COOKIE_NAME,""))
        except HTTPException as e:
            return _page("<p>Код недоступен. Войди в свой JACKSIDE заново и запроси код в течение пяти минут. Если ошибка повторится, обратись к администратору клуба.</p><a href='/account'>В кабинет</a>",e.status_code)
        return _page("<p>Скопируй код в свой профиль Mini App. Он одноразовый, не отправляй его в чат.</p><p><code>"+html.escape(code)+"</code></p><p><a href='/account'>В кабинет</a></p>")
    app.state.miniapp_link_installed=True
    return app
