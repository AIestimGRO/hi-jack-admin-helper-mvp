"""Read-only JACKSIDE consumer. Synchronization runs outside Telegram polling."""
from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo

BASE = "http://127.0.0.1:18090/api/integrations/v1"
KINDS = ("catalog", "cards", "events", "ledger")
MSK = ZoneInfo("Europe/Moscow")
SCOPES = {"vault.catalog.read", "vault.cards.read", "vault.events.read"}
log = logging.getLogger(__name__)


class JacksideError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class JacksideClient:
    def __init__(self, token, url=BASE):
        if url != BASE or not isinstance(token, str) or len(token) < 32 or not token.isascii():
            raise JacksideError("invalid connection configuration")
        self.token = token
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def get(self, path):
        from .resilience import guarded
        return guarded("jackside",lambda:self._get(path),blocked=lambda:JacksideError("circuit open"))

    def _get(self, path):
        req = Request(BASE + path, headers={"Authorization": "Bearer " + self.token})
        try:
            with self.opener.open(req, timeout=10) as response:
                raw = response.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise JacksideError("oversized response")
            result = json.loads(raw)
        except HTTPError as exc:
            raise JacksideError(f"HTTP {exc.code}") from None
        except (URLError, OSError, ValueError):
            raise JacksideError("connection or response failure") from None
        if not isinstance(result, dict) or result.get("schema_version") != 1:
            raise JacksideError("unsupported schema")
        return result

    def pages(self, kind, after=0):
        if kind not in KINDS:
            raise JacksideError("unknown entity")
        rows = []
        for _ in range(500):
            page = self.get(f"/vault/{kind}?limit=500&after_id={after}")
            batch, more = page.get("items"), page.get("has_more")
            if not isinstance(batch, list) or type(more) is not bool or len(batch) > 500:
                raise JacksideError("invalid pagination")
            for row in batch:
                if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] <= after:
                    raise JacksideError("non-increasing source id")
                after = row["id"]
                rows.append(row)
            if page.get("next_cursor") != (after if batch else None):
                raise JacksideError("invalid cursor")
            if not more:
                return rows
            if not batch:
                raise JacksideError("empty continuation")
        raise JacksideError("page limit exceeded")


def cache_path():
    return Path(os.getenv("HJOPS_JACKSIDE_CACHE", "/var/lib/hi-jack-ops-jackside/cache.sqlite3"))


def open_cache(path, *, write=False):
    path = Path(path)
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise JacksideError("unsafe cache permissions")
    conn = sqlite3.connect(path.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro"),
                           uri=True, timeout=5)
    if write:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS js_rows(kind TEXT NOT NULL,id INTEGER NOT NULL,
            payload TEXT NOT NULL, PRIMARY KEY(kind,id));
        CREATE TABLE IF NOT EXISTS js_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        """)
    else:
        conn.execute("PRAGMA query_only=ON")
    return conn


def meta(conn, key):
    row = conn.execute("SELECT value FROM js_meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def put_meta(conn, key, value):
    conn.execute("INSERT INTO js_meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, str(value)))


def rows(conn, kind):
    return [json.loads(r[0]) for r in conn.execute(
        "SELECT payload FROM js_rows WHERE kind=? ORDER BY id", (kind,))]


def sync(client, path, now=None):
    """Atomic cache update; full mutable snapshots, cursor-based immutable history."""
    now = now or datetime.now(timezone.utc)
    caps = client.get("/capabilities")
    if not SCOPES.issubset(caps.get("scopes", [])):
        raise JacksideError("required scopes missing")
    with closing(open_cache(path, write=True)) as conn:
        # Serialize timer/manual runs. Readers see the previous committed snapshot.
        conn.execute("BEGIN IMMEDIATE")
        try:
            result = {}
            for kind in KINDS:
                cursor = int(meta(conn, kind + "_cursor") or 0) if kind in {"events", "ledger"} else 0
                batch = client.pages(kind, cursor)
                if kind in {"catalog", "cards"}:
                    conn.execute("DELETE FROM js_rows WHERE kind=?", (kind,))
                for row in batch:
                    conn.execute("INSERT INTO js_rows VALUES(?,?,?) ON CONFLICT(kind,id) "
                                 "DO UPDATE SET payload=excluded.payload",
                                 (kind, row["id"], json.dumps(row, ensure_ascii=False)))
                if batch and kind in {"events", "ledger"}:
                    put_meta(conn, kind + "_cursor", batch[-1]["id"])
                result[kind] = conn.execute("SELECT count(*) FROM js_rows WHERE kind=?", (kind,)).fetchone()[0]
            put_meta(conn, "last_success", now.isoformat())
            conn.commit()
            return result
        except BaseException:
            conn.rollback()
            raise


def _local_day(value):
    return datetime.fromisoformat(value).astimezone(MSK).date() if value else None


def _clean(value):
    return " ".join(str(value or "").split())[:100]


class JacksideDesk:
    def __init__(self, settings, store):
        self.settings, self.store = settings, store
        self.enabled = os.getenv("HJOPS_JACKSIDE_ENABLED", "").lower() == "true"
        self.path = cache_path()

    def command(self, text, now=None):
        word = text.strip().casefold()
        prefix, _, query = word.partition(" ")
        aliases = {
            "джек, покажи покупки за джеккоины": "/jackside_purchases",
            "джек, покажи покупки за jackcoin": "/jackside_purchases",
            "джек, покажи джексайд": "/jackside",
            "джек, покажи погашения": "/jackside_redeemed",
        }
        prefix = aliases.get(word, prefix)
        if prefix not in {"/jackside", "/jackside_purchases", "/jackside_redeemed",
                          "/jackside_pending", "/jackside_player", "/jackside_catalog"}:
            return None
        if not self.enabled:
            return "Интеграция JACKSIDE выключена."
        now = now or datetime.now(timezone.utc)
        try:
            with closing(open_cache(self.path)) as conn:
                conn.execute("BEGIN")
                stamp = meta(conn, "last_success")
                if not stamp:
                    return "JACKSIDE: первичная синхронизация ещё не завершена."
                age = now - datetime.fromisoformat(stamp)
                day = now.astimezone(MSK).date()
                cards, events, ledger, catalog = (rows(conn, k) for k in ("cards", "events", "ledger", "catalog"))
            header = "JACKSIDE | " + day.isoformat() + "\nСинхронизация: " + datetime.fromisoformat(stamp).astimezone(MSK).strftime("%d.%m %H:%M МСК")
            if age > timedelta(minutes=15) or age < timedelta(minutes=-1):
                header += "\nВНИМАНИЕ: данные могут быть устаревшими."
            today_events = [e for e in events if _local_day(e.get("created_at")) == day]
            today_ledger = [e for e in ledger if _local_day(e.get("created_at")) == day]
            purchases = [c for c in cards if c["source_type"] == "purchase" and _local_day(c.get("created_at")) == day]
            redemptions = [e for e in today_events if e["action"] in {"redeemed", "activation_timeout_redeemed"}]
            pending = [c for c in cards if c["status"] == "active"]
            spent = -sum(e["amount"] for e in today_ledger if e["operation_type"] == "vault_purchase")
            refunded = sum(e["amount"] for e in today_ledger if e["operation_type"] == "vault_refund")
            if prefix == "/jackside":
                manual = sum(e["action"] == "redeemed" for e in redemptions)
                auto = len(redemptions) - manual
                return (header + f"\nПокупок сегодня: {len(purchases)}\nСписано: {spent} JC"
                        f"\nВозвращено: {refunded} JC\nПогашения: {manual} вручную, {auto} автоматически"
                        f"\nАктивных карт (статус источника): {len(pending)}"
                        "\nАвтопогашение не подтверждает выдачу. Сверка iiko пока не подключена.")
            if prefix == "/jackside_catalog":
                lines = [f"#{c['id']} {_clean(c['title'])} — {c['price_jc']} JC" for c in catalog if c["is_active"]]
            elif prefix == "/jackside_redeemed":
                by_id = {c["id"]: c for c in cards}
                lines = [f"#{e.get('card_id')} {_clean(by_id.get(e.get('card_id'), {}).get('reward_title'))} — "
                         + ("авто, выдача не подтверждена" if e["action"] == "activation_timeout_redeemed" else "вручную")
                         for e in redemptions]
            else:
                selected = purchases if prefix == "/jackside_purchases" else pending
                if prefix == "/jackside_player":
                    if not query.strip():
                        return "Формат: /jackside_player НИКНЕЙМ или ID"
                    selected = [c for c in cards if query.strip() == str(c["client_id"]) or
                                query.strip() == str(c.get("nickname") or "").casefold()]
                lines = [f"#{c['id']} {_clean(c.get('nickname')) or 'ID '+str(c['client_id'])}: "
                         f"{_clean(c['reward_title'])} — {c['price_paid_jc']} JC, {c['status']}"
                         for c in selected]
            tail = f"\nВсего: {len(lines)}. Показано: {min(len(lines), 20)}."
            return (header + "\n" + "\n".join(lines[:20]) + tail)[:3700]
        except (OSError, sqlite3.Error, ValueError, KeyError, JacksideError) as exc:
            log.warning("JACKSIDE cache unavailable: %s", type(exc).__name__)
            return "JACKSIDE: данные пока недоступны. Проверь синхронизацию."

    def tick(self, now=None):
        if (not self.enabled or not self.settings.sending_enabled
                or os.getenv("HJOPS_JACKSIDE_DAILY_ENABLED", "").lower() != "true"):
            return
        now = now or datetime.now(timezone.utc)
        local = now.astimezone(MSK)
        if local.hour < 13:
            return
        key = "jackside-report:" + local.date().isoformat()
        try:
            with self.store.conn:
                if self.store.conn.execute("SELECT 1 FROM outgoing WHERE event_key=?", (key,)).fetchone():
                    return
                self.store.queue(key, self.settings.owner_user_id, self.command("/jackside", now))
        except sqlite3.Error:
            log.warning("JACKSIDE report queue unavailable")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sync", action="store_true", required=True)
    parser.parse_args()
    try:
        os.umask(0o077)
        client = JacksideClient(os.getenv("HJOPS_JACKSIDE_API_TOKEN", ""),
                                os.getenv("HJOPS_JACKSIDE_API_URL", BASE))
        print("JACKSIDE sync:", sync(client, cache_path()))
    except (OSError, sqlite3.Error, ValueError, JacksideError) as exc:
        # Avoid printing exception text which may contain a URL or source payload.
        raise SystemExit("JACKSIDE sync failed: " + type(exc).__name__) from None


if __name__ == "__main__":
    main()
