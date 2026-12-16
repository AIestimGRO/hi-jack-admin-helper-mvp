"""Bounded v2 exchange for an independently authenticated browser link.

Not a login grant, wallet, mapping activation or quiz mutation. No browser
client receives a machine token. A separate default-off credential scopes v2.
"""
import hmac
import html
import os
import secrets
import uuid
from contextlib import closing
from urllib.parse import parse_qs, urlsplit
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from app import miniapp_browser_link as proof
from app.miniapp_link import _page
from app.db import connect
from app.services.member_accounts import MEMBER_COOKIE_NAME, authenticated_member

PREFIX = "/api/miniapp-bridge/v2"
PAGE = "/account/miniapp-browser-link"
MACHINE_PATHS = {PREFIX+"/link-redeem", PREFIX+"/link-check"}


def _machine_token(cfg):
    token = os.getenv("HJC_MINIAPP_BROWSER_LINK_TOKEN", "")
    if len(token)<32 or token in {cfg[0],os.getenv("HJC_MINIAPP_BRIDGE_TOKEN","")}:
        raise HTTPException(404,"not_found")
    return token


def machine_auth(request):
    cfg = proof._config()
    token = _machine_token(cfg)
    if request.url.hostname not in cfg[3]:
        raise HTTPException(404, "not_found")
    if not hmac.compare_digest(request.headers.get("authorization", "").encode(), ("Bearer "+token).encode()):
        raise HTTPException(401, "unauthorized")
    return cfg[1]


class Exchange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    target_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_instance: str = Field(pattern=r"^[A-Za-z0-9_-]{16,80}$")


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proof_id: uuid.UUID
    client_id: int = Field(strict=True, gt=0, le=2**63-1)
    source_account_id: int = Field(strict=True, gt=0, le=2**63-1)
    target_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_instance: str = Field(pattern=r"^[A-Za-z0-9_-]{16,80}$")


def install_machine_routes(api, db_path):
    @api.post(PREFIX+"/link-redeem")
    def exchange(request: Request, query: Exchange):
        if machine_auth(request) != query.source_instance:
            raise HTTPException(404, "proof_unavailable")
        return proof.redeem(db_path, **query.model_dump())

    @api.post(PREFIX+"/link-check")
    def check(request: Request, query: Check):
        if machine_auth(request) != query.source_instance:
            raise HTTPException(404, "proof_unavailable")
        return proof.check(db_path, **query.model_dump())


def install_member_page(app):
    if getattr(app.state, "miniapp_browser_link_installed", False):
        return app
    settings = app.state.settings

    def allowed(request):
        cfg = proof._config()
        _machine_token(cfg)
        if (not settings.member_portal_enabled or not settings.secure_cookie
                or request.url.hostname != urlsplit(cfg[2]).hostname):
            raise HTTPException(404, "not_found")
        return cfg

    @app.get(PAGE)
    def page(request: Request):
        allowed(request)
        with closing(connect(settings.db_path)) as conn:
            member = authenticated_member(conn, secret_key=settings.secret_key,
                token=request.cookies.get(MEMBER_COOKIE_NAME, ""), touch=False)
        if not member:
            return _page("<p>Войди в существующий аккаунт JACKSIDE.</p>"
                         "<a href='/account/login?next=%2Faccount%2Fminiapp-browser-link'>Войти</a>",403)
        csrf = secrets.token_urlsafe(32)
        request.session["miniapp_browser_csrf"] = csrf
        return _page("<p>Связывай только два своих аккаунта. Вставь код, полученный в своём профиле клуба."
                     " Не используй код, который прислал другой человек.</p>"
                     "<form method='post'><input type='hidden' name='csrf_token' value='"+html.escape(csrf,quote=True)+"'>"
                     "<label>Код из Mini App <input name='target_token' required maxlength='43' autocomplete='off'></label>"
                     "<button type='submit'>Подтвердить свой аккаунт</button></form><p><a href='/account'>В кабинет</a></p>")

    @app.post(PAGE)
    async def issue(request: Request):
        cfg = allowed(request)
        size = request.headers.get("content-length", "")
        if (request.headers.get("origin") != cfg[2] or not size.isdigit() or int(size)>1024
                or request.headers.get("content-type","").split(";")[0]!="application/x-www-form-urlencoded"):
            raise HTTPException(403,"invalid_request")
        try:
            body = await request.body()
            if len(body)>1024:
                raise ValueError()
            fields=parse_qs(body.decode("ascii"),strict_parsing=True,max_num_fields=2)
            if set(fields)!={"csrf_token","target_token"} or any(len(v)!=1 for v in fields.values()):
                raise ValueError()
            csrf,target=fields["csrf_token"][0],fields["target_token"][0]
        except (ValueError,UnicodeError):
            raise HTTPException(400,"invalid_request") from None
        expected=request.session.pop("miniapp_browser_csrf","")
        if not expected or not hmac.compare_digest(expected.encode(),csrf.encode()):
            raise HTTPException(403,"invalid_csrf")
        try:
            code=proof.issue(settings.db_path,settings,request.cookies.get(MEMBER_COOKIE_NAME,""),target)
        except HTTPException as exc:
            return _page("<p>Не удалось подтвердить связь. Войди в свой JACKSIDE заново и проверь код.</p>"
                         "<a href='/account'>В кабинет</a>",exc.status_code)
        return _page("<p>Вставь этот одноразовый код в тот же профиль Mini App. Он действует пять минут."
                     " Не передавай его другим людям.</p><p><code>"+html.escape(code)+"</code></p>"
                     "<a href='/account'>В кабинет</a>")
    app.state.miniapp_browser_link_installed=True
    return app
