"""Read-only iikoCloud client for the isolated OPS pilot.

No Telegram hooks, scheduler, writes to iiko, or model calls.
"""
from __future__ import annotations

import json
import os
import stat
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

BASE = "https://api-ru.iiko.services"
MSK = ZoneInfo("Europe/Moscow")
AUTH = "/api/v2/access_token"
READ_PATHS = frozenset({
    "/api/1/organizations",
    "/api/inventory/v2/storages/list",
    "/api/inventory/v1/stock_balance/list",
    "/api/nomenclature/v2/product/list",
    "/api/inventory/v1/counteragents/list",
    "/api/inventory/v1/incoming_invoice/list",
    "/api/inventory/v2/writeoff_document/list",
    "/api/inventory/v1/measure_units/list",
    "/api/reporting/v1/olap/columns/get",
    "/api/reporting/v1/olap/get",
    "/api/finance/v1/account/list",
    "/api/finance/v1/account-posting/list",
})


class IikoError(RuntimeError):
    """Sanitized failure; never includes request bodies, tokens or response bodies."""

    def __init__(self, path: str, status: int, reason: str = ""):
        self.path, self.status = path, status
        super().__init__(f"{path}: HTTP {status} {reason}".strip())


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def load_credentials(path: str | Path) -> dict[str, str]:
    # Refuse symlinks, world-readable files, non-regular files.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r", encoding="utf-8") as file:
        mode = os.fstat(file.fileno()).st_mode
        if not stat.S_ISREG(mode) or stat.S_IMODE(mode) & 0o077:
            raise ValueError("Credentials must be a private regular file (0600 or stricter)")
        try:
            data = json.load(file)
        except (ValueError, UnicodeError):
            raise ValueError("Invalid credentials file") from None
    keys = ("appId", "clientSecret", "apiKey")
    if not isinstance(data, dict) or not all(
        isinstance(data.get(k), str) and data[k].strip() for k in keys
    ):
        raise ValueError("Missing iiko credentials")
    return {k: data[k].strip() for k in keys}


def _transport(path: str, payload: dict, token: str | None) -> Any:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode(),
        headers=headers, method="POST",
    )
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise IikoError(path, error.code) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise IikoError(path, 0, "connection failure") from None
    except (ValueError, UnicodeError):
        raise IikoError(path, 0, "invalid response") from None


class IikoClient:
    def __init__(self, credentials, *, transport=_transport, clock=time.monotonic,
                 sleep=time.sleep, min_interval=2.0):
        self._credentials = dict(credentials)
        self._transport = transport
        self._clock = clock
        self._sleep = sleep
        self._interval = max(0.0, min_interval)
        self._last_request = None
        self._token = None
        self._expires = 0.0

    def _send(self, path, payload, token=None):
        if self._last_request is not None:
            delay = self._interval - (self._clock() - self._last_request)
            if delay > 0:
                self._sleep(delay)
        self._last_request = self._clock()
        return self._transport(path, payload, token)

    def _authorize(self):
        if not self._token or self._clock() >= self._expires:
            auth = self._send(AUTH, self._credentials)
            token = auth.get("token") if isinstance(auth, dict) else None
            if not isinstance(token, str) or not token:
                raise IikoError(AUTH, 0, "missing token")
            self._token = token
            # Conservative local cache; retry once on an expired server token.
            self._expires = self._clock() + 3000
        return self._token

    def read(self, path: str, payload: dict) -> Any:
        if path not in READ_PATHS:
            raise ValueError("Method is not in the read-only allowlist")
        token = self._authorize()
        try:
            return self._send(path, payload, token)
        except IikoError as error:
            if error.status != 401:
                raise
            self._token = None
            return self._send(path, payload, self._authorize())

    def pages(self, path: str, payload: dict, *, key="items", page_size=50,
              max_pages=200) -> list[dict]:
        """Collect every page or fail; never silently return a partial snapshot."""
        if page_size <= 0 or max_pages <= 0:
            raise ValueError("Invalid page bounds")
        rows, offset, expected = [], 0, None
        for _ in range(max_pages):
            page = self.read(path, {**payload, "limit": page_size, "offset": offset})
            if not isinstance(page, dict):
                raise IikoError(path, 0, "invalid page")
            batch, total = page.get(key), page.get("totalCount")
            if (not isinstance(batch, list) or not all(isinstance(x, dict) for x in batch)
                    or type(total) is not int or total < 0):
                raise IikoError(path, 0, "missing page metadata")
            if expected is not None and total != expected:
                raise IikoError(path, 0, "record count changed during paging")
            expected = total
            if page.get("offset", offset) != offset:
                raise IikoError(path, 0, "unexpected offset")
            if not batch and offset < total:
                raise IikoError(path, 0, "premature empty page")
            rows.extend(batch)
            offset += len(batch)
            if offset == total:
                return rows
            if offset > total:
                raise IikoError(path, 0, "invalid record count")
        raise IikoError(path, 0, "page limit reached")

    def products(self):
        return self.pages("/api/nomenclature/v2/product/list", {"filters": []},
                          page_size=100)

    def stock(self, organization_id: str, at: datetime):
        if at.tzinfo is None or at.utcoffset() is None:
            raise ValueError("Timezone-aware stock timestamp required")
        return self.pages("/api/inventory/v1/stock_balance/list", {
            "organizationId": organization_id,
            "balanceAt": at.astimezone(MSK).strftime("%Y-%m-%dT%H:%M:%S"),
            "shouldIncludeDetails": True,
        })
