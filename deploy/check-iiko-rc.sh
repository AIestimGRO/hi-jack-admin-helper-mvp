#!/usr/bin/env bash
# Unified candidate acceptance. Run as root from a temporary clone.
# Never starts/stops the production bot or sends Telegram messages.
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
# R2.1 baseline explicitly excludes the unverified postings method.
export HJOPS_IIKO_FINANCE_ENABLED=false
: "${PYTHON:?Set PYTHON to the temporary test venv interpreter}"
: "${HJOPS_IIKO_ORGANIZATION:?Set organization ID}"
DB=${HJOPS_IIKO_DATABASE:-/var/lib/hi-jack-ops-iiko-test/inventory.sqlite}
CREDS=${HJOPS_IIKO_CREDENTIALS:-/etc/hi-jack-ops-iiko-test.json}
echo "=== COMPLETE OPS REGRESSION ==="
"$PYTHON" -m pytest -q -p no:cacheprovider tests/test_ops_*.py
echo "=== LIVE SCHEDULER ==="
SYNC=0
"$PYTHON" -m ops_agent.iiko_scheduler --run --credentials "$CREDS" --database "$DB" --organization "$HJOPS_IIKO_ORGANIZATION" || SYNC=$?
echo "=== HISTORY ==="
HISTORY=0
# A rate-limited/unauthorized API should not immediately receive a backfill.
if "$PYTHON" - "$DB" "$HJOPS_IIKO_ORGANIZATION" <<'PY'
import sqlite3, sys
from datetime import datetime, timezone, timedelta
with sqlite3.connect(sys.argv[1]) as db:
    row = db.execute("SELECT finished_at FROM iiko_sync_runs WHERE organization_id=? AND status='failed' AND (error LIKE '%HTTP 429%' OR error LIKE '%HTTP 401%') ORDER BY finished_at DESC LIMIT 1", (sys.argv[2],)).fetchone()
if row and datetime.now(timezone.utc)-datetime.fromisoformat(row[0]) < timedelta(minutes=15):
    raise SystemExit(1)
PY
then
  "$PYTHON" -m ops_agent.iiko_scheduler --backfill --credentials "$CREDS" --database "$DB" --organization "$HJOPS_IIKO_ORGANIZATION" || HISTORY=$?
else
  echo "History deferred: global API cooldown"
  HISTORY=1
fi
echo "=== DATABASE AND ANALYTICS ACCEPTANCE ==="
"$PYTHON" - "$DB" "$HJOPS_IIKO_ORGANIZATION" <<'PY'
import sys, sqlite3, json
from datetime import datetime
from ops_agent.iiko import MSK
from ops_agent.iiko_analytics import report, day_rows, purchase_prices
from ops_agent.iiko_history import history_start
from ops_agent.iiko_scheduler import CORE_JOBS, latest_slot
from ops_agent.iiko_storage import _utc
path, org = sys.argv[1:]
now = datetime.now(MSK)
today = now.date()
complete = True
with sqlite3.connect(path) as db:
    for job in CORE_JOBS:
        slot = _utc(latest_slot(job, now))
        row = db.execute("SELECT status,error,payload FROM iiko_sync_runs WHERE organization_id=? AND job=? AND slot_at=?", (org,job,slot)).fetchone()
        if not row:
            print(job, "NO DATA")
            complete = False
        elif row[0] != "ok":
            print(job, row[0], row[1])
            complete = False
        else:
            data = json.loads(row[2])
            print(job, "OK", {k: len(v) for k,v in data.items()})
    print("finance DEFERRED: posting API is optional and disabled in R2.1")
    start = history_start(today)
    for job in ("sales", "invoices", "writeoffs"):
        rows, covered = day_rows(db, org, job, start, today)
        print("History", job, covered, "/", (today-start).days, "days;", len(rows), "records")
        if covered != (today-start).days:
            complete = False
        if job == "invoices":
            print("Comparable purchase price groups:", len(purchase_prices(rows)))
    for kind in ("daily", "stock", "prices", "finance"):
        result = report(db, org, today, kind)
        print("Report", kind, "generated:", bool(result), "characters:", len(result))
    integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
    print("Integrity:", integrity)
    if integrity != "ok" or not complete:
        raise SystemExit(1)
PY
echo "=== RC RESULT: sync=$SYNC history=$HISTORY ==="
if [[ "$SYNC" != 0 || "$HISTORY" != 0 ]]; then
  echo "RC requires API review; running bot unchanged"
  exit 1
fi
echo "=== RC BASELINE ACCEPTANCE COMPLETE (financial postings deferred) ==="
