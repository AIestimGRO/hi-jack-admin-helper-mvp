"""Resumable six-calendar-month history. No API writes."""
import json
import calendar
from datetime import datetime, timedelta, timezone
from .iiko import MSK
from .iiko_feeds import collect_feed
from .iiko_storage import _utc

JOBS = ("sales", "invoices", "writeoffs")


def history_start(today):
    month = today.year * 12 + today.month - 1 - 6
    year, m = divmod(month, 12)
    return today.replace(year=year, month=m+1,
                         day=min(today.day, calendar.monthrange(year, m+1)[1]))


def windows(today):
    start = history_start(today)
    while start < today:
        end = min(start + timedelta(days=7), today)
        yield start, end
        start = end


def prepare_history(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS iiko_history (
        organization_id TEXT NOT NULL, job TEXT NOT NULL,
        date_from TEXT NOT NULL, date_to TEXT NOT NULL,
        collected_at TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY(organization_id,job,date_from,date_to)
    )""")
    conn.commit()


def backfill(store, client, org, now=None):
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(MSK).date()
    conn = store.conn
    prepare_history(conn)
    done = 0
    for start, end in windows(today):
        for job in JOBS:
            key = (org, job, start.isoformat(), end.isoformat())
            if conn.execute("SELECT 1 FROM iiko_history WHERE organization_id=? AND job=? AND date_from=? AND date_to=?", key).fetchone():
                continue
            data = collect_feed(client, org, job, now, date_from=start, date_to=end)
            with conn:
                conn.execute("INSERT INTO iiko_history VALUES(?,?,?,?,?,?)",
                             (*key, _utc(datetime.now(timezone.utc)),
                              json.dumps(data, ensure_ascii=False, allow_nan=False)))
            done += 1
            print("history", job, start, end, len(data[job]), flush=True)
    return done
