"""Opt-in Telegram bridge, read-only local data, owner-reviewed tasks."""
from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .ai import Finding
from .iiko import MSK
from .iiko_analytics import latest, open_readonly, report, stock_issues, load_audit_config

log = logging.getLogger(__name__)
COMMANDS = {"/iiko": "daily", "/iiko_stock": "stock", "/iiko_prices": "prices",
            "/iiko_finance": "finance", "/iiko_stock_raw": "stock_raw"}
PHRASES = {"джек, покажи остатки": "stock", "джек, покажи закупочные цены": "prices",
           "джек, покажи финансы": "finance", "джек, покажи отчёт": "daily"}


class IikoDesk:
    def __init__(self, settings, store):
        self.settings, self.store = settings, store
        self.enabled = os.getenv("HJOPS_IIKO_ENABLED", "").lower() == "true"
        self.path = Path(os.getenv("HJOPS_IIKO_DATABASE", "/var/lib/hi-jack-ops-iiko-test/inventory.sqlite"))
        self.org = os.getenv("HJOPS_IIKO_ORGANIZATION", "")
        self.audit_path = os.getenv("HJOPS_IIKO_AUDIT_CONFIG", "/var/lib/hi-jack-ops-iiko-test/audit.json")
        self.target = None
        if self.enabled:
            if not self.org:
                raise ValueError("iiko organization required")
            target = int(os.getenv("HJOPS_IIKO_REPORT_CHAT_ID", "0"))
            if target and target not in settings.strategy_chat_ids:
                raise ValueError("iiko reports require an explicit strategy chat")
            self.target = target or settings.owner_user_id
            store.conn.execute("""CREATE TABLE IF NOT EXISTS iiko_alert_state (
                organization_id TEXT PRIMARY KEY, signature TEXT NOT NULL,
                last_snapshot TEXT NOT NULL)""")
            store.conn.commit()

    def audit_config(self):
        from .stock_policy import policy_maps
        config=load_audit_config(self.audit_path)
        maps={k:dict(v) for k,v in policy_maps(config).items()}
        if self.store.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='r22_policy'").fetchone():
            for kind,key,value in self.store.conn.execute("SELECT kind,selector,mode FROM r22_policy WHERE organization_id=?", (self.org,)):
                maps[kind][key]=value
        return {**config,"stock_policy":maps}

    def command(self, text):
        word = text.strip().casefold()
        kind = COMMANDS.get(word) or PHRASES.get(word)
        query = ""
        if not kind and word and word.split(maxsplit=1)[0] in ("/iiko_stock", "/iiko_stock_raw", "/iiko_prices") and " " in word:
            prefix, query = word.split(maxsplit=1)
            kind = COMMANDS[prefix]
        if kind is None:
            return None
        if not self.enabled:
            return "Интеграция iiko пока выключена."
        try:
            with open_readonly(self.path) as db:
                return report(db, self.org, datetime.now(MSK).date(), kind, self.audit_config(), query)
        except (OSError, sqlite3.Error, ValueError, KeyError):
            return "Данные iiko пока недоступны. Проверь журнал синхронизации."

    def tick(self, manager, now=None):
        if not self.enabled or not self.settings.sending_enabled:
            return
        now = now or datetime.now(timezone.utc)
        local = now.astimezone(MSK)
        key = "iiko-report:" + local.date().isoformat()
        needs_report = local.hour >= 13 and not self.store.conn.execute(
            "SELECT 1 FROM outgoing WHERE event_key=?", (key,)).fetchone()
        try:
            with open_readonly(self.path) as db:
                catalog, cat_at, _ = latest(db, self.org, "catalog")
                stock, stock_at, _ = latest(db, self.org, "stock")
                config=self.audit_config()
                if needs_report:
                    text = report(db, self.org, local.date(), audit_config=config)
                    with self.store.conn:
                        self.store.queue(key, self.target, text)
                if (not self.settings.management_enabled or not cat_at or not stock_at
                        or now - datetime.fromisoformat(stock_at) > timedelta(hours=14)):
                    return
                old = self.store.conn.execute(
                    "SELECT signature,last_snapshot FROM iiko_alert_state WHERE organization_id=?",
                    (self.org,)).fetchone()
                if old and old[1] == stock_at:
                    return
                issues = stock_issues(catalog, stock, include_low=True, audit_config=config)
                signature = hashlib.sha256(repr(sorted((s,p) for s,p,_ in issues)).encode()).hexdigest() if issues else ""
                with self.store.conn:
                    if issues and (not old or old[0] != signature):
                        summary = "Сверить отрицательные остатки и позиции ниже минимума с фактическим наличием и документами."
                        detail = summary + "\n" + "\n".join(x[2] for x in issues[:30])
                        # Synthetic update IDs are negative and namespaced. This item
                        # has no real Telegram source message; it remains private.
                        digest = hashlib.sha256(("iiko:" + self.org + ":" + stock_at).encode()).digest()
                        update_id = -(int.from_bytes(digest[:8], "big") % (2**62) + 1)
                        finding = Finding(True, summary, "operations", "normal")
                        item_id = self.store.create_item(update_id=update_id,
                            chat_id=self.settings.owner_user_id, message_id=0,
                            source_type="iiko", text=detail, finding=finding)
                        manager.capture(item_id, finding, detail)
                        self.store.queue("iiko-alert:" + str(item_id), self.settings.owner_user_id,
                            f"Новая задача #{item_id} (ожидает подтверждения):\n{detail}\n/approve {item_id}")
                    self.store.conn.execute("""INSERT INTO iiko_alert_state VALUES(?,?,?)
                        ON CONFLICT(organization_id) DO UPDATE SET signature=excluded.signature,
                        last_snapshot=excluded.last_snapshot""", (self.org, signature, stock_at))
        except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
            log.warning("iiko bridge unavailable: %s", type(exc).__name__)
