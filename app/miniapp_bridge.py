"""Isolated read-only bridge for existing, separately verified member mappings.

No creation, account linking, login grants, wallet edits, or award writes.
A dedicated machine credential is required; never expose this path publicly.
"""
import hmac
import os
import re
import sqlite3
from datetime import datetime, timezone
from contextlib import closing
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from pydantic import BaseModel, ConfigDict, Field
from app import miniapp_link, miniapp_browser_link_routes, miniapp_native_identity, miniapp_native_runtime

PREFIX = "/api/miniapp-bridge/v1"
INSTANCE = re.compile(r"[A-Za-z0-9_-]{16,80}")


class MemberQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: int = Field(strict=True, gt=0, le=2**63-1)
    telegram_id: str = Field(pattern=r"^[1-9][0-9]{0,15}$")
    source_instance: str = Field(pattern=r"^[A-Za-z0-9_-]{16,80}$")


def _authorized(request):
    token = os.getenv("HJC_MINIAPP_BRIDGE_TOKEN", "")
    instance = os.getenv("HJC_MINIAPP_BRIDGE_INSTANCE", "")
    hosts = {h.strip().lower() for h in os.getenv("HJC_MINIAPP_BRIDGE_HOSTS", "").split(",") if h.strip()}
    if (os.getenv("HJC_MINIAPP_BRIDGE_ENABLED") != "true" or len(token) < 32
            or not INSTANCE.fullmatch(instance) or request.url.hostname not in hosts):
        raise HTTPException(404, "not_found")
    if not hmac.compare_digest(request.headers.get("authorization", "").encode(), ("Bearer " + token).encode()):
        raise HTTPException(401, "unauthorized")
    return instance


def _check_member(conn, query):
    # No lookup by phone, nickname, email or unverified app_user_id.
    # Both supplied IDs must match a single active existing member.
    matches = conn.execute("""
        SELECT c.id, c.telegram_user_id, a.is_active, a.email_verified_at
        FROM clients c LEFT JOIN member_accounts a ON a.client_id=c.id
        WHERE c.telegram_user_id=?
    """, (query.telegram_id,)).fetchall()
    if (len(matches) != 1 or matches[0]["id"] != query.client_id
            or matches[0]["is_active"] != 1 or not matches[0]["email_verified_at"]):
        raise HTTPException(404, "mapping_unavailable")


def read_member(db_path, query):
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        _check_member(conn, query)
        balance = conn.execute("SELECT COALESCE(SUM(amount),0) FROM jackcoin_ledger WHERE client_id=?",
                               (query.client_id,)).fetchone()[0]
        # Submission observations only: campaign versions, daily releases and
        # anti-cheat evidence must be normalized before rank qualification.
        stats = conn.execute("""
            SELECT COUNT(*) AS completed_submissions,
                   COALESCE(SUM(CASE WHEN correct_count=max_correct_count THEN 1 ELSE 0 END),0) AS perfect_submissions
            FROM quiz_submissions
            WHERE client_id=? AND main_round_completed=1 AND max_correct_count>0
                AND is_duplicate=0 AND timed_out=0
        """, (query.client_id,)).fetchone()
        return {"schema_version":1, "source_instance":query.source_instance,
                "client_id":query.client_id, "telegram_id":query.telegram_id,
                "jc_balance":int(balance),
                "recorded_completed_submissions":int(stats["completed_submissions"]),
                "recorded_perfect_submissions":int(stats["perfect_submissions"]),
                "rank_facts":None, "coverage":"recorded_submissions_not_unique_quizzes"}


def read_growth(db_path, query):
    """Existing attribution observations, not the new unified award rules."""
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        _check_member(conn, query)
        # Compare actual first recorded valid-looking submission with fixed
        # attribution. A prior submission prevents claiming an existing player
        # as a new digital referral. Validity/identity review remains separate.
        row = conn.execute("""
            WITH direct AS (
                SELECT invited_client_id, created_at, qualified_at
                FROM referral_qualification_progress
                WHERE referrer_client_id=? AND invited_client_id<>?
            ), observations AS (
                SELECT d.invited_client_id, d.created_at, d.qualified_at,
                       MIN(julianday(s.created_at)) AS first_completed
                FROM direct d LEFT JOIN quiz_submissions s
                  ON s.client_id=d.invited_client_id AND s.main_round_completed=1
                  AND s.max_correct_count>0 AND s.is_duplicate=0 AND s.timed_out=0
                GROUP BY d.invited_client_id,d.created_at,d.qualified_at
            )
            SELECT COUNT(*) AS attributed,
                   COALESCE(SUM(CASE WHEN qualified_at IS NOT NULL THEN 1 ELSE 0 END),0) AS legacy_qualified,
                   COALESCE(SUM(CASE WHEN first_completed>julianday(created_at) THEN 1 ELSE 0 END),0) AS observed_after,
                   COALESCE(SUM(CASE WHEN first_completed<=julianday(created_at) THEN 1 ELSE 0 END),0) AS observed_prior
            FROM observations
        """, (query.client_id,query.client_id)).fetchone()
        return {"schema_version":1,"source_instance":query.source_instance,
                "client_id":query.client_id,"telegram_id":query.telegram_id,
                "attributed_direct":int(row["attributed"]),
                "legacy_qualified":int(row["legacy_qualified"]),
                "observed_first_completion_after_attribution":int(row["observed_after"]),
                "observed_completion_at_or_before_attribution":int(row["observed_prior"]),
                "coverage":"source_observations_not_unified_qualification",
                "rank_facts":None}


def read_lobby(db_path,query):
    """Same featured-issue selection, read-only explicit modern releases only."""
    from app.jackside_multi_runtime import current_featured_issue_runtime
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as conn:
        conn.row_factory=sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        _check_member(conn,query)
        now=datetime.now(timezone.utc)
        featured=current_featured_issue_runtime(conn,now=now,read_only_modern=True)
        issue=None
        if featured:
            campaign=conn.execute("SELECT current_version FROM quiz_campaigns WHERE code=?",
                (featured["campaign_code"],)).fetchone()
            version=int(campaign["current_version"] or 1)
            attempt=conn.execute("""SELECT status FROM quiz_attempts
                WHERE client_id=? AND campaign_code=? AND campaign_version=?
                ORDER BY id DESC LIMIT 1""",(query.client_id,featured["campaign_code"],version)).fetchone()
            completed=conn.execute("""SELECT 1 FROM quiz_submissions
                WHERE client_id=? AND campaign_code=? AND campaign_version=? AND main_round_completed=1
                  AND is_duplicate=0 AND timed_out=0 LIMIT 1""",
                (query.client_id,featured["campaign_code"],version)).fetchone()
            issue={"id":int(featured["id"]),"title":str(featured["title"])[:160],
                "campaign_code":str(featured["campaign_code"]),"campaign_version":version,
                "status":featured["status"],"starts_at":featured["starts_at"],"ends_at":featured["ends_at"],
                "main_question_count":int(featured["main_question_count"]),
                "participation":"completed" if completed else "attempt_recorded" if attempt else "not_started"}
        return {"schema_version":1,"source_instance":query.source_instance,"client_id":query.client_id,
            "telegram_id":query.telegram_id,"coverage":"modern_featured_issue_read_only",
            "server_now":now.isoformat(),"issue":issue}


def build_bridge(db_path, source_app=None):
    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)

    @api.middleware("http")
    async def no_cache(request, call_next):
        try:
            if request.url.path in miniapp_native_identity.NATIVE_PATHS:
                miniapp_native_identity.machine_auth(request)
            elif request.url.path in miniapp_browser_link_routes.MACHINE_PATHS:
                miniapp_browser_link_routes.machine_auth(request)
            elif request.url.path in {PREFIX+"/link-redeem",PREFIX+"/link-check"}:
                miniapp_link.machine_auth(request)
            else:
                _authorized(request)
            if request.method=="POST":
                size=request.headers.get("content-length","")
                if not size.isdigit() or int(size)>4096 or request.headers.get("content-type","").split(";")[0]!="application/json":
                    raise HTTPException(400,"invalid_request")
            response = await call_next(request)
        except HTTPException as exc:
            response=JSONResponse({"detail":exc.detail},status_code=exc.status_code)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @api.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        if request.url.path in miniapp_browser_link_routes.MACHINE_PATHS | miniapp_native_identity.NATIVE_PATHS:
            # FastAPI normally echoes invalid input; never reflect a proof code.
            return JSONResponse({"detail":"invalid_request"},status_code=422)
        return await request_validation_exception_handler(request,exc)

    @api.exception_handler(sqlite3.Error)
    async def source_error(request, exc):
        return JSONResponse({"detail":"source_unavailable"},status_code=503)

    @api.post(PREFIX + "/member-summary")
    def summary(request: Request, query: MemberQuery):
        if _authorized(request) != query.source_instance:
            raise HTTPException(404,"mapping_unavailable")
        return read_member(db_path, query)


    @api.post(PREFIX + "/growth-summary")
    def growth(request: Request, query: MemberQuery):
        if _authorized(request) != query.source_instance:
            raise HTTPException(404,"mapping_unavailable")
        return read_growth(db_path, query)

    @api.post(PREFIX+"/quiz-lobby")
    def quiz_lobby(request: Request,query: MemberQuery):
        if os.getenv("HJC_MINIAPP_QUIZ_LOBBY_ENABLED")!="true" or _authorized(request)!=query.source_instance:
            raise HTTPException(404,"mapping_unavailable")
        return read_lobby(db_path,query)

    miniapp_link.install_machine_routes(api,db_path)
    miniapp_browser_link_routes.install_machine_routes(api,db_path)
    if source_app is not None:
        miniapp_native_runtime.install_routes(api,source_app)
    return api


class BridgeDispatch:
    def __init__(self, app, integration):
        self.app, self.integration = app, integration

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] == "http" and (path == "/api/miniapp-bridge" or path.startswith("/api/miniapp-bridge/")):
            await self.integration(scope, receive, send)
        else:
            await self.app(scope, receive, send)


def install_miniapp_bridge(app):
    if not getattr(app.state, "miniapp_bridge_installed", False):
        app.add_middleware(BridgeDispatch, integration=build_bridge(app.state.settings.db_path,app))
        app.state.miniapp_bridge_installed = True
    return app
