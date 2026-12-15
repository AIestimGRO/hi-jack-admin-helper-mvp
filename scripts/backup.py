#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path


REQUIRED = {"clients", "member_accounts", "member_sessions", "admins", "quiz_submissions", "jackcoin_ledger"}
STAMP = "%Y%m%dT%H%M%SZ"
DB = "club_tools.sqlite3"


def validate(snapshot: Path) -> None:
    if snapshot.is_symlink() or not snapshot.is_file() or snapshot.stat().st_size == 0:
        raise ValueError("Missing or empty JACKSIDE snapshot")
    if any(os.path.lexists(str(snapshot) + x) for x in ("-wal", "-shm", "-journal")):
        raise ValueError("Snapshot is not standalone")
    uri = snapshot.absolute().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
            raise ValueError("JACKSIDE integrity check failed")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not REQUIRED <= tables or not db.execute("SELECT 1 FROM clients LIMIT 1").fetchone():
            raise ValueError("Missing JACKSIDE tables or clients")
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("JACKSIDE foreign key check failed")


def backup_database(source: Path, destination: Path) -> None:
    if not source.is_file() or not source.stat().st_size:
        raise ValueError("No readable database for backup")
    deadline = time.monotonic() + 180

    def progress(_status: int, _remaining: int, _total: int) -> None:
        if time.monotonic() > deadline:
            raise TimeoutError("JACKSIDE online backup timed out")

    # Read committed WAL through SQLite. Never create a database at the source.
    with closing(sqlite3.connect(source.absolute().as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(destination)) as dst:
            src.backup(dst, pages=256, progress=progress)
    validate(destination)


def copy_runtime_data(project: Path, destination: Path, live: Path | None = None) -> None:
    data = project / "data"
    if not data.exists():
        return
    if data.is_symlink() or not data.is_dir():
        raise ValueError("Unexpected data directory")
    live = (live or data / DB).resolve()

    def ignore(directory: str, names: list[str]) -> set[str]:
        parent = Path(directory)
        skipped = set()
        for name in names:
            item = parent / name
            if item.is_symlink():
                raise ValueError("Runtime symlink cannot be backed up safely")
            if name.startswith(DB) or (parent.resolve() == live.parent and
                                      (name == live.name or name.startswith(live.name + "-"))):
                skipped.add(name)
        return skipped

    shutil.copytree(data, destination / "data", ignore=ignore)


def rotate(root: Path, current: Path, days: int) -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    expired = []
    fallback = False
    for child in sorted(root.iterdir(), reverse=True):
        if child == current or child.is_symlink() or not child.is_dir():
            continue
        try:
            created = datetime.strptime(child.name, STAMP).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if child.name != created.strftime(STAMP) or not (child / DB).is_file():
            continue
        if created < cutoff:
            expired.append(child)
        elif not fallback and child.name < current.name:
            try:
                validate(child / DB)
            except (ValueError, sqlite3.Error, OSError):
                continue
            fallback = True
    # Keep the older recovery points if this would leave only today's snapshot.
    if fallback:
        for child in expired:
            if child.parent == root and not child.is_symlink() and child.resolve().parent == root:
                shutil.rmtree(child)


def main() -> None:
    parser = argparse.ArgumentParser(description="Back up Hi Jack Club Admin Helper")
    parser.add_argument("--project", default="/opt/hi-jack-admin-helper")
    parser.add_argument("--destination", default="/opt/hi-jack-club-tools-backups")
    parser.add_argument("--keep-days", type=int, default=14)
    args = parser.parse_args()

    project = Path(args.project).resolve()
    destination_root = Path(args.destination).resolve()
    if project == Path("/") or destination_root == Path("/"):
        raise SystemExit("Refusing to use filesystem root")
    if args.keep_days < 1:
        raise ValueError("Retention must be positive")
    if destination_root.is_relative_to(project / "data"):
        raise ValueError("Backup destination overlaps runtime data")
    db_path = Path(os.getenv("HJC_DB_PATH", str(project / "data" / DB))).resolve()
    if db_path.is_relative_to(destination_root) or not db_path.is_file():
        raise ValueError("Invalid source database")
    destination_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = destination_root / datetime.now(timezone.utc).strftime(STAMP)
    if os.path.lexists(destination):
        raise FileExistsError("Backup timestamp already exists")
    # Keep incomplete output private and outside the timestamp namespace.
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=destination_root) as stage:
        pending = Path(stage)
        output = pending / "snapshot"
        output.mkdir(mode=0o700)
        backup_database(db_path, output / DB)
        copy_runtime_data(project, output, db_path)
        for relative in (
            ".env",
            "deploy/hi-jack-admin-helper.service",
            "deploy/club.hijackpoker.ru.nginx",
            "deploy/quiz.hijackpoker.ru.nginx",
        ):
            source = project / relative
            if source.exists():
                target = output / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
        output.rename(destination)
    rotate(destination_root, destination, args.keep_days)
    print(destination)


if __name__ == "__main__":
    main()
