"""Private, atomic inventory snapshots for the read-only OPS pilot.

Manual CLI only. No Telegram, scheduling, model calls or production DB changes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import stat
from datetime import datetime, timezone
from pathlib import Path

from .iiko import IikoClient, load_credentials

FIELDS = {
    "products": ("productId", "name", "type", "amountUnitId", "isDeleted",
                 "code", "productArticle", "parentGroupId", "categoryId",
                 "defaultSalePrice", "estimatedPurchasePrice", "invoiceSupplierId",
                 "defaultMinimumStoreBalanceLevel", "minimumStoreBalanceLevels",
                 "maximumStoreBalanceLevels", "revision"),
    "stores": ("id", "name", "type", "organizationId", "deleted", "revision"),
    "units": ("id", "name", "fullName", "code", "isDeleted"),
    "stock": ("organizationId", "storeId", "productId", "quantity", "costSum"),
}
IDS = {"products": ("productId",), "stores": ("id",), "units": ("id",),
       "stock": ("storeId", "productId")}


def _utc(value):
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timezone-aware timestamp required")
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _normalize(kind, rows, org):
    if not isinstance(rows, list):
        raise ValueError(f"{kind}: invalid rows")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError(f"{kind}: invalid row")
        keys = [row.get(k) for k in IDS[kind]]
        if not all(isinstance(k, str) and k for k in keys):
            raise ValueError(f"{kind}: missing identifier")
        if kind == "stock" and row.get("organizationId") != org:
            raise ValueError("stock: wrong organization")
        key = json.dumps(keys, separators=(",", ":"))
        if key in result:
            raise ValueError(f"{kind}: duplicate identifier")
        result[key] = {k: row[k] for k in FIELDS[kind] if k in row}
    return result


def collect_inventory(client, org, at):
    """Fetch complete datasets before opening a write transaction."""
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
    units = client.pages("/api/inventory/v1/measure_units/list", {}, key="entities")
    return {
        "stores": rows, "units": units, "products": client.products(),
        "stock": client.stock(org, at),
    }


class InventoryStore:
    def __init__(self, path):
        path = Path(path)
        # A dedicated private directory also protects SQLite auxiliary files.
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        parent = path.parent.lstat()
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
            raise ValueError("Database directory must be private and owned by the service user")
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise ValueError("Database must be a private regular file owned by the service user")
        finally:
            os.close(fd)
        self.conn = sqlite3.connect(path, timeout=30)
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS inventory_snapshots (
                id INTEGER PRIMARY KEY,
                organization_id TEXT NOT NULL,
                requested_at TEXT NOT NULL,
                collected_at TEXT NOT NULL,
                digest TEXT NOT NULL,
                UNIQUE (organization_id, requested_at)
            );
            CREATE TABLE IF NOT EXISTS inventory_rows (
                snapshot_id INTEGER NOT NULL REFERENCES inventory_snapshots(id),
                kind TEXT NOT NULL,
                row_key TEXT NOT NULL,
                payload TEXT NOT NULL,
                PRIMARY KEY (snapshot_id, kind, row_key)
            );
        """)

    def close(self):
        self.conn.close()

    def save(self, org, at, datasets):
        if not org or set(datasets) != set(FIELDS):
            raise ValueError("All four inventory datasets are required")
        normalized = {k: _normalize(k, v, org) for k, v in datasets.items()}
        packed = json.dumps(normalized, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256(packed.encode()).hexdigest()
        requested = _utc(at)
        # Idempotent for the same timestamp and same content. Conflicting
        # contents never overwrite an earlier observation.
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            existing = self.conn.execute(
                "SELECT id,digest FROM inventory_snapshots WHERE organization_id=? AND requested_at=?",
                (org, requested)).fetchone()
            if existing:
                if existing[1] != digest:
                    raise ValueError("Snapshot timestamp already has different data")
                return existing[0], False
            cursor = self.conn.execute(
                "INSERT INTO inventory_snapshots(organization_id,requested_at,collected_at,digest) VALUES(?,?,?,?)",
                (org, requested, _utc(datetime.now(timezone.utc)), digest))
            snapshot_id = cursor.lastrowid
            self.conn.executemany(
                "INSERT INTO inventory_rows(snapshot_id,kind,row_key,payload) VALUES(?,?,?,?)",
                ((snapshot_id, kind, key, json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False))
                 for kind, rows in normalized.items() for key, row in rows.items()))
        return snapshot_id, True

    def latest(self, org):
        row = self.conn.execute(
            "SELECT id,requested_at,collected_at FROM inventory_snapshots "
            "WHERE organization_id=? ORDER BY requested_at DESC LIMIT 1", (org,)).fetchone()
        if row is None:
            return None
        datasets = {kind: [] for kind in FIELDS}
        for kind, payload in self.conn.execute(
            "SELECT kind,payload FROM inventory_rows WHERE snapshot_id=? ORDER BY kind,row_key", (row[0],)):
            datasets[kind].append(json.loads(payload))
        return {"id": row[0], "requested_at": row[1], "collected_at": row[2],
                "datasets": datasets}


def main():
    parser = argparse.ArgumentParser(description="Manual read-only inventory snapshot")
    parser.add_argument("--credentials", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--organization", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    at = datetime.now(timezone.utc).replace(microsecond=0)
    client = IikoClient(load_credentials(args.credentials))
    datasets = collect_inventory(client, args.organization, at)
    store = InventoryStore(args.database)
    try:
        snapshot_id, created = store.save(args.organization, at, datasets)
        print("Snapshot:", snapshot_id, "created:", created)
        for kind, rows in datasets.items():
            print(kind, len(rows))
        print("Database integrity:", store.conn.execute("PRAGMA integrity_check").fetchone()[0])
        print("IIKO INVENTORY SNAPSHOT OK")
    finally:
        store.close()


if __name__ == "__main__":
    main()
