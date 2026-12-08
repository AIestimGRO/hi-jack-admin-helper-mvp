"""R2.1.3: one-shot scheduler for independent read-only inventory feeds.

Invoke periodically from a dedicated service. No Telegram, OpenAI or iiko writes.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .iiko import IikoClient, IikoError, MSK, load_credentials
from .iiko_storage import InventoryStore, _normalize, _utc
from .iiko_feeds import collect_feed
from .iiko_finance import collect_directory, collect_finance
from .iiko_history import backfill
from . import iiko_deletion_audit

# Only implemented jobs are enabled. Future sales/invoice/finance/report
# jobs must not appear successful before their collectors exist.
SCHEDULE = {"catalog": (3,), "stock": (3, 15),
            "sales": (3, 15), "invoices": (3, 15),
            "writeoffs": (3, 15),
            "directory": (3,), "finance": (12,)}
RETRY_DELAY = timedelta(minutes=15)
CORE_JOBS = tuple(job for job in SCHEDULE if job != "finance")


def enabled_jobs(finance_enabled=False):
    return tuple(SCHEDULE) if finance_enabled else CORE_JOBS


def latest_slot(job, now):
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Timezone-aware time required")
    local = now.astimezone(MSK)
    if job == iiko_deletion_audit.JOB:
        noon = local.replace(hour=12, minute=0, second=0, microsecond=0)
        return noon if noon <= local else noon - timedelta(days=1)
    if job == "directory":
        monday = (local - timedelta(days=local.weekday())).replace(hour=3, minute=0, second=0, microsecond=0)
        return monday if monday <= local else monday - timedelta(days=7)
    candidates = [local.replace(hour=h, minute=0, second=0, microsecond=0)
                  for h in SCHEDULE[job]]
    return max(s if s <= local else s - timedelta(days=1) for s in candidates)


def collect_catalog(client, org):
    organizations = client.read("/api/1/organizations", {})
    if not isinstance(organizations, dict) or not any(
        isinstance(o, dict) and o.get("id") == org
        for o in organizations.get("organizations", [])
    ):
        raise ValueError("Configured organization not available")
    stores = client.read("/api/inventory/v2/storages/list", {"limit": 100, "offset": 0})
    rows = stores.get("stores") if isinstance(stores, dict) else None
    if not isinstance(rows, list) or len(rows) >= 100:
        raise ValueError("stores: completeness not confirmed")
    return {"stores": rows, "units": client.pages(
        "/api/inventory/v1/measure_units/list", {}, key="entities"),
        "products": client.products()}


def collect(client, org, job, at):
    if job == iiko_deletion_audit.JOB:
        return iiko_deletion_audit.collect(client, org, at)
    if job == "catalog":
        data = collect_catalog(client, org)
    elif job == "stock":
        data = {"stock": client.stock(org, at)}
    elif job in ("sales", "invoices", "writeoffs"):
        return collect_feed(client, org, job, at)
    else:
        raise ValueError("Unknown job")
    return {kind: list(_normalize(kind, rows, org).values()) for kind, rows in data.items()}


def prepare(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS iiko_sync_runs (
            organization_id TEXT NOT NULL,
            job TEXT NOT NULL,
            slot_at TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('ok','failed')),
            attempts INTEGER NOT NULL,
            requested_at TEXT NOT NULL,
            finished_at TEXT NOT NULL,
            payload TEXT,
            error TEXT,
            PRIMARY KEY (organization_id,job,slot_at)
        )
    """)
    conn.commit()


def run_due(store, client, org, *, clock=lambda: datetime.now(timezone.utc), jobs=None):
    """Caller holds the process lock. Publish only validated complete datasets."""
    conn = store.conn
    prepare(conn)
    now = clock()
    results = {}
    recent_global_failure = conn.execute(
        "SELECT finished_at FROM iiko_sync_runs WHERE organization_id=? "
        "AND status='failed' AND (error LIKE '%HTTP 429%' OR error LIKE '%HTTP 401%') "
        "ORDER BY finished_at DESC LIMIT 1", (org,)
    ).fetchone()
    if recent_global_failure and now - datetime.fromisoformat(recent_global_failure[0]) < RETRY_DELAY:
        return {"api": "retry cooldown"}
    for job in (enabled_jobs() if jobs is None else jobs):
        slot = _utc(latest_slot(job, now))
        row = conn.execute(
            "SELECT status,attempts,finished_at FROM iiko_sync_runs "
            "WHERE organization_id=? AND job=? AND slot_at=?", (org, job, slot)
        ).fetchone()
        if row and row[0] == "ok":
            results[job] = "already complete"
            continue
        if row and clock() - datetime.fromisoformat(row[2]) < RETRY_DELAY:
            results[job] = "retry cooldown"
            continue
        requested = clock()
        error = None
        payload = None
        try:
            if job == "directory":
                datasets = collect_directory(client)
            elif job == "finance":
                directory = conn.execute(
                    "SELECT payload FROM iiko_sync_runs WHERE organization_id=? AND job='directory' AND status='ok' ORDER BY slot_at DESC LIMIT 1", (org,)).fetchone()
                if not directory:
                    raise ValueError("No account directory")
                datasets = collect_finance(client, org, requested, json.loads(directory[0])["accounts"])
            else:
                datasets = collect(client, org, job, requested)
            payload = json.dumps(datasets, ensure_ascii=False, sort_keys=True, allow_nan=False)
            status = "ok"
            results[job] = "ok: " + ", ".join(f"{k}={len(v)}" for k,v in datasets.items())
        except Exception as exc:
            status = "failed"
            # Never persist raw API responses or arbitrary exception text.
            error = str(exc) if isinstance(exc, IikoError) else type(exc).__name__
            results[job] = "failed: " + error
        with conn:
            conn.execute("""
                INSERT INTO iiko_sync_runs
                    (organization_id,job,slot_at,status,attempts,requested_at,finished_at,payload,error)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(organization_id,job,slot_at) DO UPDATE SET
                    status=excluded.status,attempts=excluded.attempts,
                    requested_at=excluded.requested_at,finished_at=excluded.finished_at,
                    payload=excluded.payload,error=excluded.error
            """, (org, job, slot, status, (row[1] if row else 0)+1,
                  _utc(requested), _utc(clock()), payload, error))
        # A global rate limit or authorization failure should not trigger further API calls.
        if status == "failed" and error and ("HTTP 429" in error or "HTTP 401" in error):
            break
    return results


def prepare_refresh(conn):
    """Owner/control-plane request, consumed only by the credentialed scheduler."""
    prepare(conn)
    conn.execute("""CREATE TABLE IF NOT EXISTS iiko_manual_refresh (
        organization_id TEXT NOT NULL, request_id TEXT NOT NULL,
        requested_at TEXT NOT NULL, status TEXT NOT NULL
            CHECK(status IN ('pending','ok','failed')),
        finished_at TEXT, error TEXT,
        PRIMARY KEY(organization_id,request_id))""")
    conn.commit()


def request_refresh(conn,org,request_id,now=None):
    if not org or not isinstance(request_id,str) or not 1<=len(request_id)<=100:
        raise ValueError("Invalid manual refresh request")
    prepare_refresh(conn)
    with conn:
        if conn.execute("SELECT 1 FROM iiko_manual_refresh WHERE organization_id=? AND status='pending'",(org,)).fetchone():
            return False
        return conn.execute("INSERT OR IGNORE INTO iiko_manual_refresh(organization_id,request_id,requested_at,status) VALUES(?,?,?,'pending')",
            (org,request_id,_utc(now or datetime.now(timezone.utc)))).rowcount==1


def run_manual_refresh(store,client,org,*,clock=lambda:datetime.now(timezone.utc)):
    """Caller holds existing sync lock. Fetch catalog and stock, publish together.
    Never overwrite a scheduled observation or call iiko write endpoints.
    """
    conn=store.conn
    prepare_refresh(conn)
    row=conn.execute("SELECT request_id FROM iiko_manual_refresh WHERE organization_id=? AND status='pending' ORDER BY requested_at LIMIT 1",(org,)).fetchone()
    if not row:return None
    now=clock()
    recent=conn.execute("""SELECT finished_at FROM iiko_sync_runs WHERE organization_id=?
        AND status='failed' AND (error LIKE '%HTTP 429%' OR error LIKE '%HTTP 401%')
        ORDER BY finished_at DESC LIMIT 1""",(org,)).fetchone()
    if recent and now-datetime.fromisoformat(recent[0])<RETRY_DELAY:return "retry cooldown"
    request_id=row[0]
    stamp=_utc(now)
    # The slot is a unique actual observation time, not an artificial
    # future slot. If a scheduled slot already exists, wait for the next tick.
    if conn.execute("SELECT 1 FROM iiko_sync_runs WHERE organization_id=? AND job IN ('catalog','stock') AND slot_at=?",(org,stamp)).fetchone():
        return "retry cooldown"
    job="catalog"
    try:
        cat=collect(client,org,job,now)
        job="stock"
        stock=collect(client,org,job,now)
        packed=[(name,json.dumps(data,ensure_ascii=False,sort_keys=True,allow_nan=False)) for name,data in (("catalog",cat),("stock",stock))]
    except Exception as exc:
        error=str(exc) if isinstance(exc,IikoError) else type(exc).__name__
        with conn:
            conn.execute("INSERT INTO iiko_sync_runs VALUES(?,?,?,?,?,?,?,?,?)",(org,job,stamp,"failed",1,stamp,_utc(clock()),None,error))
            conn.execute("UPDATE iiko_manual_refresh SET status='failed',finished_at=?,error=? WHERE organization_id=? AND request_id=?",(_utc(clock()),error,org,request_id))
        return "failed: "+error
    with conn:
        for name,payload in packed:
            conn.execute("INSERT INTO iiko_sync_runs VALUES(?,?,?,?,?,?,?,?,?)",(org,name,stamp,"ok",1,stamp,_utc(clock()),payload,None))
        conn.execute("UPDATE iiko_manual_refresh SET status='ok',finished_at=? WHERE organization_id=? AND request_id=?",(_utc(clock()),org,request_id))
    return "ok: catalog and stock"


def main():
    parser = argparse.ArgumentParser(description="iiko inventory scheduler, one tick")
    parser.add_argument("--run", action="store_true", help="Execute due jobs (default: show plan)")
    parser.add_argument("--backfill", action="store_true", help="Backfill six months, resume from saved windows")
    parser.add_argument("--finance", action="store_true", help="Opt in to experimental account postings")
    parser.add_argument("--credentials")
    parser.add_argument("--database")
    parser.add_argument("--organization")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    jobs = enabled_jobs(args.finance or os.getenv("HJOPS_IIKO_FINANCE_ENABLED", "").lower() == "true")
    for job in jobs:
        print(job, "latest slot:", latest_slot(job, now).isoformat())
    if "finance" not in jobs:
        print("finance: disabled (experimental account postings; basic OLAP available)")
    if not args.run and not args.backfill:
        print("PLAN ONLY; no API or database access")
        return
    if not all((args.credentials, args.database, args.organization)):
        parser.error("--run requires credentials, database and organization")
    os.umask(0o077)
    store = InventoryStore(args.database)
    try:
        # The private directory has already been validated by InventoryStore.
        lock = Path(args.database).with_suffix(".sync.lock")
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("Another synchronization is running; skipped")
                return
            client = IikoClient(load_credentials(args.credentials))
            if args.backfill:
                print("New history windows:", backfill(store, client, args.organization))
                return
            results = run_due(store, client, args.organization, jobs=jobs)
            # Separate audit snapshot at noon, ready for the 13:00 report.
            if datetime.now(MSK).hour >= 12 and not any("HTTP 429" in v or "HTTP 401" in v or v == "retry cooldown" for v in results.values()):
                results.update(run_due(store, client, args.organization, jobs=(iiko_deletion_audit.JOB,)))
            manual=run_manual_refresh(store,client,args.organization)
            if manual is not None:results["manual_refresh"]=manual
            for job, result in results.items():
                print(job, result)
            integrity = store.conn.execute("PRAGMA integrity_check").fetchone()[0]
            print("Database integrity:", integrity)
            if integrity != "ok" or any(r.startswith("failed:") or r == "retry cooldown" for r in results.values()):
                raise SystemExit(1)
        finally:
            os.close(fd)
    finally:
        store.close()


if __name__ == "__main__":
    main()
