"""Opt-in Telegram bridge, read-only local data, owner-reviewed tasks."""
from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .ai import Finding
from . import report_profiles, iiko_deletion_audit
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
        from .inventory_ledger import InventoryLedger
        self.inventory=InventoryLedger(settings,store,self)
        report_profiles.schema(store.conn)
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
        return {**config,"stock_policy":maps,"physical_counts":self.inventory.latest_counts()}

    def daily_report(self, db, today, config):
        _,fields=report_profiles.current(self.store.conn)
        selected=[f for f in (fields or report_profiles.DEFAULT) if f not in ("stock","finance","writeoffs")]
        rating_text=None
        if "rating" in selected:
            day=today-timedelta(days=1)
            if os.getenv("HJOPS_JACKCLUB_ENABLED")=="true":
                try:
                    from .jackclub.transport import clients,history
                    read,_=clients()
                    scheduled=any(t["started_at"].astimezone(MSK).date()==day for t in history(read))
                    rating_text=report_profiles.tournament_summary(self.store.conn,day) if scheduled else ""
                except Exception as exc:
                    log.warning("Rating calendar unavailable: %s",type(exc).__name__)
                    rating_text="Рейтинг: расписание недоступно; отсутствие турнира не подтверждено."
            else:
                rating_text=report_profiles.tournament_summary(self.store.conn,day)
        return report_profiles.render(db,self.org,today,selected,config,rating_text=rating_text,compact=True)

    def preference(self, update, message, role, chat, sender, text, private_owner):
        if not self.settings.sending_enabled or sender!=self.settings.owner_user_id: return False
        if not private_owner and not (chat==self.target and role=="strategy"): return False
        if message.get("forward_origin"): return False
        mid=(message.get("reply_to_message") or {}).get("message_id")
        anchored=bool(mid and self.store.conn.execute("SELECT 1 FROM outgoing WHERE target_chat_id=? AND sent_message_id=? AND (event_key LIKE 'iiko-report:%' OR (event_key LIKE 'owner-response:%' AND text LIKE 'JACK • iiko •%'))",(chat,mid)).fetchone())
        self.store.conn.execute("SAVEPOINT report_preference")
        try:
            if not self.store.record_update(update):
                self.store.conn.execute("ROLLBACK TO report_preference");self.store.conn.execute("RELEASE report_preference");return False
            answer=report_profiles.change(self.store.conn,sender,text,anchored)
            if answer is None:
                self.store.conn.execute("ROLLBACK TO report_preference");self.store.conn.execute("RELEASE report_preference");return False
            self.store.queue("owner-response:"+str(update),sender,answer)
            self.store.conn.execute("RELEASE report_preference");return True
        except Exception:
            self.store.conn.execute("ROLLBACK TO report_preference");self.store.conn.execute("RELEASE report_preference");raise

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
                if kind=="daily": return self.daily_report(db,datetime.now(MSK).date(),self.audit_config())
                return report(db, self.org, datetime.now(MSK).date(), kind, self.audit_config(), query)
        except (OSError, sqlite3.Error, ValueError, KeyError):
            return "Данные iiko пока недоступны. Проверь журнал синхронизации."

    def tick(self, manager, now=None):
        if not self.enabled or not self.settings.sending_enabled:
            return
        now = now or datetime.now(timezone.utc)
        local = now.astimezone(MSK)
        # Owner-only deletion report runs even on days without a tournament or stock snapshot.
        try:
            iiko_deletion_audit.queue_daily(self.store, self.settings, self.path, self.org, local)
        except Exception as exc:
            log.warning("iiko deletion audit unavailable: %s", type(exc).__name__)
        key = "iiko-report:" + local.date().isoformat()
        needs_report = local.hour >= 13 and not self.store.conn.execute(
            "SELECT 1 FROM outgoing WHERE event_key=?", (key,)).fetchone()
        try:
            with open_readonly(self.path) as db:
                catalog, cat_at, _ = latest(db, self.org, "catalog")
                stock, stock_at, _ = latest(db, self.org, "stock")
                config=self.audit_config()
                if needs_report:
                    text = self.daily_report(db,local.date(),config)
                    with self.store.conn:
                        self.store.queue(key, self.target, text)
                        issues=stock_issues(catalog,stock,audit_config=config) if cat_at and stock_at else None
                        if issues is None:
                            chunks=["Отрицательные учётные остатки: данные недоступны."]
                        else:
                            header=f"JACK • склад • {local:%d.%m.%Y}\nОтрицательные учётные остатки: {len(issues)}\nСнимок: {datetime.fromisoformat(stock_at).astimezone(MSK):%d.%m %H:%M} МСК"
                            chunks=[header]
                            for _,_,detail in sorted(issues,key=lambda x:x[2]):
                                if len(chunks[-1])+len(detail)>3400: chunks.append("Продолжение списка:")
                                chunks[-1]+="\n"+detail
                        for idx,chunk in enumerate(chunks):
                            self.store.queue(f"iiko-negative-private:{local.date().isoformat()}:{idx}",self.settings.owner_user_id,chunk)
                if (not self.settings.management_enabled or not cat_at or not stock_at
                        or now - datetime.fromisoformat(stock_at) > timedelta(hours=14)):
                    return
                old = self.store.conn.execute(
                    "SELECT signature,last_snapshot FROM iiko_alert_state WHERE organization_id=?",
                    (self.org,)).fetchone()
                if old and old[1] == stock_at:
                    return
                from .supply_stock import operational_issues
                issues = operational_issues(catalog,stock,self.org,config,stock_at=stock_at,now=now)
                signature = hashlib.sha256(repr(sorted((s,p) for s,p,_ in issues)).encode()).hexdigest() if issues else ""
                with self.store.conn:
                    if issues and (not old or old[0] != signature):
                        summary = "Сверить консолидированные остатки и позиции ниже минимума с фактическим наличием и документами."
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
