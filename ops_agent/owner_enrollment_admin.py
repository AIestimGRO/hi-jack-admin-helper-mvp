"""Private administrative API. Serve only on a restricted Unix socket.

No browser route, bearer-token input, private signing key, or implicit approval.
The independent administrator signs the exact operation from preview.
"""
import base64
import binascii
import json
import logging

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.concurrency import run_in_threadpool

from .owner_core import CoreRejected
from .owner_enrollment_broker import EnrollmentBroker

LOG = logging.getLogger(__name__)
MAX_BODY = 4096


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


async def _payload(request: Request, keys):
    if (request.headers.get("origin") is not None
            or request.headers.get("cookie") is not None
            or request.headers.get("authorization") is not None
            or request.headers.get("content-type", "").split(";")[0] != "application/json"):
        raise CoreRejected("administrative_request_invalid")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            raise CoreRejected("administrative_request_invalid")
        body.extend(chunk)
    try:
        value = json.loads(body, object_pairs_hook=_unique_pairs)
        if not isinstance(value, dict) or set(value) != set(keys):
            raise ValueError("invalid shape")
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise CoreRejected("administrative_request_invalid") from None


def _signature(value):
    if not isinstance(value, str) or len(value) != 88:
        raise CoreRejected("administrative_signature_invalid")
    try:
        raw = base64.b64decode(value, validate=True)
        if len(raw) != 64 or base64.b64encode(raw).decode("ascii") != value:
            raise ValueError("invalid signature")
        return raw
    except (ValueError, binascii.Error):
        raise CoreRejected("administrative_signature_invalid") from None


def _reply(data, status=200):
    return JSONResponse(data, status_code=status, headers={
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
        "Referrer-Policy": "no-referrer",
    })


def build_admin_app(broker):
    if not isinstance(broker, EnrollmentBroker):
        raise TypeError("independent enrollment broker required")

    def handler(keys, fn):
        async def endpoint(request):
            try:
                payload = await _payload(request, keys)
                result = await run_in_threadpool(fn, payload)
                return _reply(result)
            except CoreRejected as exc:
                return _reply({"error": str(exc)}, 409)
            except Exception as exc:
                LOG.warning("Enrollment admin request failed: %s", type(exc).__name__)
                return _reply({"error": "administrative_unavailable_check_receipt"}, 503)
        return endpoint

    return Starlette(debug=False, routes=[
        Route("/v1/enrollment/preview", handler({"request_id"},
              lambda p: broker.preview(p["request_id"])), methods=["POST"]),
        Route("/v1/enrollment/approve", handler({"request_id", "signature"},
              lambda p: broker.apply(p["request_id"], _signature(p["signature"]))), methods=["POST"]),
        Route("/v1/enrollment/receipt", handler({"request_id"},
              lambda p: broker.receipt(p["request_id"])), methods=["POST"]),
        Route("/v1/enrollment/revoke-preview", handler({"binding_id"},
              lambda p: broker.request_revocation(p["binding_id"])), methods=["POST"]),
    ])
