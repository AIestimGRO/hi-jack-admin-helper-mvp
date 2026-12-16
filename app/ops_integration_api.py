"""Isolated machine-to-machine JACKSIDE API. No member/admin session or writes."""
from __future__ import annotations

import hmac
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse

PREFIX = "/api/integrations/v1"
READ_SCOPES = frozenset({
    "vault.catalog.read", "vault.cards.read", "vault.events.read",
    "vault.reconciliation.read",
})
RESERVED_SCOPES = frozenset({
    "quiz.history.read", "quiz.questions.read", "quiz.draft.create",
    "quiz.draft.edit", "quiz.schedule", "quiz.publish",
})


def _csv(name: str) -> set[str]:
    return {part.strip() for part in os.getenv(name, "").split(",") if part.strip()}


def _authorize(request: Request) -> set[str]:
    token = os.getenv("HJC_OPS_API_TOKEN", "")
    hosts = {host.lower().rstrip(".") for host in _csv("HJC_OPS_API_HOSTS")}
    if (
        os.getenv("HJC_OPS_API_ENABLED", "").lower() not in {"1", "true"}
        or len(token) < 32 or not hosts
        or (request.url.hostname or "").lower().rstrip(".") not in hosts
    ):
        raise HTTPException(404, "not_found")
    supplied = request.headers.get("authorization", "")
    if not hmac.compare_digest(supplied.encode(), ("Bearer " + token).encode()):
        raise HTTPException(401, "invalid_service_credentials")
    return _csv("HJC_OPS_API_SCOPES") & READ_SCOPES


def _require(scope: str):
    def check(granted: set[str] = Depends(_authorize)) -> None:
        if scope not in granted:
            raise HTTPException(403, "insufficient_scope")
    return check


def _connect_readonly(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def _utc(value):
    if value is None:
        return None
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _range(clauses, params, column, since, until):
    for operator, value in ((">=", since), ("<", until)):
        if value is not None:
            if value.tzinfo is None:
                raise HTTPException(422, "timezone_required")
            clauses.append(f"julianday({column}) {operator} julianday(?)")
            params.append(_utc(value))
    if since is not None and until is not None and since >= until:
        raise HTTPException(422, "invalid_period")


def _page(path, sql, clauses, params, id_column, limit, times=()):
    sql += " WHERE " + " AND ".join(clauses)
    sql += f" ORDER BY {id_column} ASC LIMIT ?"
    with closing(_connect_readonly(path)) as conn:
        rows = [dict(row) for row in conn.execute(sql, [*params, limit + 1])]
    more = len(rows) > limit
    rows = rows[:limit]
    for row in rows:
        for field in times:
            row[field] = _utc(row[field])
    return {"schema_version": 1, "items": rows, "has_more": more,
            "next_cursor": rows[-1]["id"] if rows else None}


def build_ops_api(db_path: Path) -> FastAPI:
    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None,
                  dependencies=[Depends(_authorize)], redirect_slashes=False)

    @api.middleware("http")
    async def private_response(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @api.exception_handler(HTTPException)
    async def http_error(request, exc):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    @api.exception_handler(sqlite3.Error)
    async def database_error(request, exc):
        return JSONResponse({"error": "source_unavailable"}, status_code=503)

    @api.get(PREFIX + "/health")
    def health():
        with closing(_connect_readonly(db_path)) as conn:
            conn.execute("SELECT id FROM vault_reward_events LIMIT 1").fetchone()
        return {"schema_version": 1, "status": "ok"}

    @api.get(PREFIX + "/capabilities")
    def capabilities(granted: set[str] = Depends(_authorize)):
        return {"schema_version": 1, "scopes": sorted(granted),
                "reserved_scopes": sorted(RESERVED_SCOPES), "quiz_write_enabled": False}

    @api.get(PREFIX + "/vault/catalog", dependencies=[Depends(_require("vault.catalog.read"))])
    def catalog(after_id: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500)):
        return _page(db_path, """
            SELECT c.id,c.code,c.title,c.category,c.price_jc,c.validity_days,
                   c.inventory_total,c.is_active,c.updated_at,
                   (SELECT COUNT(*) FROM vault_member_rewards r
                    WHERE r.catalog_reward_id=c.id AND r.status<>'cancelled') AS inventory_used
            FROM vault_catalog_rewards c
        """, ["c.id>?"], [after_id], "c.id", limit, ("updated_at",))

    @api.get(PREFIX + "/vault/cards", dependencies=[Depends(_require("vault.cards.read"))])
    def cards(after_id: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
              card_id: int | None = Query(None, ge=1), status: str | None = None,
              source_type: str | None = None, since: datetime | None = None,
              until: datetime | None = None):
        clauses, params = ["r.id>?"], [after_id]
        if card_id is not None:
            clauses.append("r.id=?")
            params.append(card_id)
        if status is not None:
            if status not in {"active", "redeemed", "expired", "cancelled"}:
                raise HTTPException(422, "invalid_status")
            clauses.append("r.status=?")
            params.append(status)
        if source_type is not None:
            if source_type not in {"purchase", "final_prize", "admin"}:
                raise HTTPException(422, "invalid_source_type")
            clauses.append("r.source_type=?")
            params.append(source_type)
        _range(clauses, params, "r.created_at", since, until)
        return _page(db_path, """
            SELECT r.id,r.client_id,cl.nickname,r.catalog_reward_id,c.title AS reward_title,
                   r.source_type,r.price_paid_jc,r.status,r.created_at,r.valid_from,
                   r.valid_until,r.activated_at,r.activation_expires_at,r.redeemed_at,
                   r.redeemed_by_admin_id,r.cancelled_at,r.cancelled_by_admin_id,
                   CASE WHEN r.status='redeemed' THEN
                     (SELECT e.action FROM vault_reward_events e
                      WHERE e.member_reward_id=r.id AND e.action IN
                      ('redeemed','activation_timeout_redeemed') ORDER BY e.id DESC LIMIT 1)
                   END AS redemption_event
            FROM vault_member_rewards r
            JOIN vault_catalog_rewards c ON c.id=r.catalog_reward_id
            LEFT JOIN clients cl ON cl.id=r.client_id
        """, clauses, params, "r.id", limit,
            ("created_at","valid_from","valid_until","activated_at",
             "activation_expires_at","redeemed_at","cancelled_at"))

    @api.get(PREFIX + "/vault/reconciliation", dependencies=[Depends(_require("vault.reconciliation.read"))])
    def reconciliation(after_id: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
                       since: datetime | None = None, until: datetime | None = None):
        # Closed cards only. Never return the numeric activation code, card
        # bearer code, or a fingerprint of a currently redeemable card.
        # The service token holder can enumerate the 10,000 possible codes;
        # this is a transport/storage minimization measure, not anonymity.
        clauses = ["r.id>?", "r.status IN ('redeemed','expired','cancelled')"]
        params = [after_id]
        _range(clauses, params, "r.activated_at", since, until)
        page = _page(db_path, """
            SELECT r.id,r.catalog_reward_id,r.status,r.activated_at,
                   r.activation_expires_at,r.redeemed_at,r.cancelled_at,
                   r.activation_code
            FROM vault_member_rewards r
        """, clauses, params, "r.id", limit,
            ("activated_at","activation_expires_at","redeemed_at","cancelled_at"))
        key = hmac.digest(os.environ["HJC_OPS_API_TOKEN"].encode(),
                          b"jackside/reconciliation/key/v1", "sha256")
        for row in page["items"]:
            code = row.pop("activation_code")
            row["code_fingerprint"] = (
                hmac.digest(key, f"card:{row['id']}:{code}".encode(), "sha256").hex()
                if isinstance(code, str) and re.fullmatch(r"[0-9]{4}", code)
                and row["activated_at"] and row["activation_expires_at"] else None
            )
        return page

    @api.get(PREFIX + "/vault/events", dependencies=[Depends(_require("vault.events.read"))])
    def events(after_id: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
               since: datetime | None = None, until: datetime | None = None):
        clauses, params = ["e.id>?"], [after_id]
        _range(clauses, params, "e.created_at", since, until)
        return _page(db_path, """
            SELECT e.id,e.member_reward_id AS card_id,e.catalog_reward_id,
                   e.client_id,e.action,e.admin_id AS actor_id,e.created_at,
                   CASE WHEN e.admin_id IS NOT NULL THEN 'admin'
                        WHEN e.action IN ('purchase_issued','activated') THEN 'member'
                        ELSE 'system_or_unknown' END AS actor_type
            FROM vault_reward_events e
        """, clauses, params, "e.id", limit, ("created_at",))

    @api.get(PREFIX + "/vault/ledger", dependencies=[Depends(_require("vault.events.read"))])
    def ledger(after_id: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
               since: datetime | None = None, until: datetime | None = None):
        clauses = ["l.id>?", "l.source_type='vault_reward'",
                   "l.operation_type IN ('vault_purchase','vault_refund')"]
        params = [after_id]
        _range(clauses, params, "l.created_at", since, until)
        return _page(db_path, """
            SELECT l.id,l.client_id,l.amount,l.operation_type,l.source_id AS card_id,
                   l.created_by_admin_id AS actor_id,l.created_at
            FROM jackcoin_ledger l
        """, clauses, params, "l.id", limit, ("created_at",))

    return api


class _IntegrationDispatch:
    """Bypass legacy request middleware that may perform business writes."""
    def __init__(self, app, integration, quiz):
        self.quiz = quiz
        self.app = app
        self.integration = integration

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] == "http" and (
            path == "/api/integrations" or path.startswith("/api/integrations/")
        ):
            handler = self.quiz if path.startswith("/api/integrations/v1/quiz/") else self.integration
            await handler(scope, receive, send)
        else:
            await self.app(scope, receive, send)


def install_ops_api(app: FastAPI) -> FastAPI:
    if not getattr(app.state, "ops_api_installed", False):
        from app.quiz_publish_api import build_quiz_api
        db_path = app.state.settings.db_path
        app.add_middleware(_IntegrationDispatch, integration=build_ops_api(db_path), quiz=build_quiz_api(db_path))
        app.state.ops_api_installed = True
    return app
