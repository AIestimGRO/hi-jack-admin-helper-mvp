"""Private, explicitly enabled JACK QUIZ publisher. Never shares the read-only OPS key."""
import hmac
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from app.db import connect

PREFIX = "/api/integrations/v1/quiz/"
_MAX_BYTES = 65536
_SHARED = (
    "HJC_OPS_API_TOKEN", "HJC_SECRET_KEY", "HJC_MINIAPP_BRIDGE_TOKEN", "HJC_MINIAPP_NATIVE_TOKEN",
    "HJC_MINIAPP_LINK_TOKEN", "HJC_MINIAPP_BROWSER_LINK_TOKEN", "HJC_TELEGRAM_BOT_TOKEN",
)


def _grant(request: Request, write: bool) -> int:
    secret = os.getenv("HJC_QUIZ_API_TOKEN", "")
    host = os.getenv("HJC_QUIZ_API_HOST", "").strip().lower()
    actor = os.getenv("HJC_QUIZ_API_ADMIN_ID", "")
    if (os.getenv("HJC_QUIZ_API_ENABLED") != "true" or not host
            or request.url.scheme != "https" or request.url.hostname != host
            or not re.fullmatch(r"[a-zA-Z0-9_-]{32,160}", secret)
            or not re.fullmatch(r"[1-9][0-9]{0,17}", actor)
            or any(secret == os.getenv(k) for k in _SHARED)):
        raise HTTPException(404, "not_found")
    supplied = request.headers.getlist("authorization")
    if len(supplied) != 1 or not hmac.compare_digest(supplied[0].encode(), ("Bearer " + secret).encode()):
        raise HTTPException(401, "unauthorized")
    if write and os.getenv("HJC_QUIZ_PUBLISH_ENABLED") != "true":
        raise HTTPException(403, "publication_disabled")
    return int(actor)


def _object(pairs):
    data = dict(pairs)
    if len(pairs) != len(data):
        raise ValueError("ambiguous request")
    return data


async def _body(request: Request, write: bool):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "json_required")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > _MAX_BYTES:
            raise HTTPException(413, "request_too_large")
        raw.extend(chunk)
    try:
        body = json.loads(raw.decode("utf8"), object_pairs_hook=_object)
        expected = {"payload", "approval"} if write else {"payload"}
        if (type(body) is not dict or set(body) != expected or type(body["payload"]) is not dict
                or (write and (not isinstance(body["approval"], str) or
                               not re.fullmatch(r"[a-f0-9]{64}", body["approval"])))):
            raise ValueError()
        json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError, OverflowError):
        raise HTTPException(422, "invalid_request") from None
    return body


def _execute(path, actor, body, write, verify=False):
    from app.quiz_publish import verify_receipt, QuizPublishError, preview, publish

    if not Path(path).is_file():
        raise HTTPException(503, "database_unavailable")
    try:
        with closing(connect(path)) as conn:
            if not write or verify:
                conn.execute("PRAGMA query_only=ON")
            if not conn.execute("""SELECT 1 FROM admins a WHERE a.id=? AND a.role='master_admin'
                    AND a.is_active=1 AND NOT EXISTS (
                    SELECT 1 FROM admin_access_profiles p WHERE p.admin_id=a.id)""", (actor,)).fetchone():
                raise HTTPException(403, "owner_required")
            payload = body["payload"]
            if not write:
                view = preview(conn, payload)
                return {"schema_version": 1, "sha256": view["sha256"], "payload": payload, "terms": view["terms"]}
            # The service repeats the actor and exact hash checks under the write lock.
            result = (verify_receipt(conn,payload,approval=body["approval"]) if verify else
                      publish(conn, payload, approval=body["approval"], admin_id=actor))
            return {"schema_version": 1, "issue_id": result["issue_id"], "campaign": result["campaign"],
                    "sha256": result["sha256"], "starts_at": payload["starts_at"],
                    "status": result["status"], "created": result["created"]}
    except QuizPublishError:
        raise HTTPException(409 if write else 422, "quiz_rejected") from None
    except (sqlite3.Error, OSError):
        raise HTTPException(503, "source_unavailable") from None
    except (TypeError, KeyError, ValueError, OverflowError):
        raise HTTPException(422, "invalid_quiz") from None


def build_quiz_api(db_path: Path) -> FastAPI:
    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)

    @api.middleware("http")
    async def no_store(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @api.exception_handler(HTTPException)
    async def clean_error(request, exc):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    async def dispatch(request: Request, write: bool):
        actor = _grant(request, write)
        body = await _body(request, write)
        return await run_in_threadpool(_execute, db_path, actor, body, write)

    @api.post(PREFIX + "preview")
    async def preview_quiz(request: Request):
        return await dispatch(request, False)

    @api.post(PREFIX + "publish")
    async def publish_quiz(request: Request):
        return await dispatch(request, True)

    @api.post(PREFIX + "verify")
    async def verify_quiz(request: Request):
        actor = _grant(request, True)
        body = await _body(request, True)
        return await run_in_threadpool(_execute, db_path, actor, body, True, True)

    return api
