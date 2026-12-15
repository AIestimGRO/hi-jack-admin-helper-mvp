"""Only synthetic local databases in temporary directories, no production paths."""
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from scripts import backup


class BackupRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / "project"
        self.data = self.project / "data"
        self.data.mkdir(parents=True)
        self.source = self.data / "club_tools.sqlite3"
        self.archive = self.root / "backups"
        self.previous = self.archive / "20000101T010000Z"
        self.previous.mkdir(parents=True)
        (self.previous / "club_tools.sqlite3").write_bytes(b"synthetic previous")
        env = patch.dict(os.environ, {"HJC_DB_PATH": str(self.source)})
        env.start()
        self.addCleanup(env.stop)

    def invoke(self, days=14):
        args = ["backup.py", "--project", str(self.project), "--destination",
                str(self.archive), "--keep-days", str(days)]
        out = StringIO()
        with patch.object(sys, "argv", args), redirect_stdout(out):
            backup.main()
        return Path(out.getvalue().strip())

    def seed(self, source=None):
        with closing(sqlite3.connect(source or self.source)) as db:
            db.executescript("""
                CREATE TABLE clients(id INTEGER PRIMARY KEY);
                INSERT INTO clients VALUES(1);
                CREATE TABLE jackcoin_ledger(client_id REFERENCES clients(id), amount INTEGER);
                CREATE TABLE quiz_submissions(id INTEGER PRIMARY KEY);
                CREATE TABLE member_accounts(id INTEGER PRIMARY KEY);
                CREATE TABLE member_sessions(id INTEGER PRIMARY KEY);
                CREATE TABLE admins(id INTEGER PRIMARY KEY);
            """)

    def rejected(self):
        with self.assertRaises((ValueError, sqlite3.Error, SystemExit, OSError)):
            self.invoke()
        self.assertEqual(list(self.archive.iterdir()), [self.previous])
        self.assertEqual((self.previous / "club_tools.sqlite3").read_bytes(), b"synthetic previous")

    def test_missing_source_preserves_previous(self):
        self.rejected()
        self.assertFalse(self.source.exists())

    def test_zero_bytes_preserves_previous(self):
        self.source.touch()
        self.rejected()

    def test_unrelated_database_preserves_previous(self):
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("CREATE TABLE unrelated(a)")
        self.rejected()

    def test_broken_reference_preserves_previous(self):
        self.seed()
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("INSERT INTO jackcoin_ledger VALUES(2, 1)")
            db.commit()
        self.rejected()

    def test_media_failure_no_partial_publication_or_rotation(self):
        self.seed()
        with patch.object(backup, "copy_runtime_data", side_effect=OSError("test")):
            self.rejected()

    def test_zero_retention_rejected(self):
        self.seed()
        with self.assertRaises((ValueError, SystemExit)):
            self.invoke(0)
        self.assertTrue(self.previous.is_dir())

    def test_online_backup_sees_committed_wal_and_preserves_a_fallback(self):
        self.seed()
        (self.data / "quiz-media").mkdir()
        (self.data / "quiz-media/p.png").write_bytes(b"synthetic")
        with closing(sqlite3.connect(self.source)) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            writer.execute("INSERT INTO jackcoin_ledger VALUES(1, 23)")
            writer.commit()
            writer.execute("INSERT INTO jackcoin_ledger VALUES(1, 99)")
            done = self.invoke()
            writer.rollback()
        self.assertTrue(self.previous.is_dir())
        self.assertEqual((done / "data/quiz-media/p.png").read_bytes(), b"synthetic")
        self.assertFalse((done / "data/club_tools.sqlite3-wal").exists())
        self.assertTrue((done / "club_tools.sqlite3").is_file())
        if os.name == "posix":
            self.assertEqual(done.stat().st_mode & 0o077, 0)
        with closing(sqlite3.connect((done / "club_tools.sqlite3").as_uri() + "?mode=ro&immutable=1",
                                     uri=True)) as restored:
            self.assertEqual(restored.execute("SELECT * FROM jackcoin_ledger").fetchall(), [(1, 23)])

    def test_override_excludes_raw_custom_database_and_wal(self):
        other = self.data / "custom.sqlite3"
        self.seed(other)
        with patch.dict(os.environ, {"HJC_DB_PATH": str(other)}), closing(sqlite3.connect(other)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("INSERT INTO jackcoin_ledger VALUES(1, 33)")
            writer.commit()
            done = self.invoke()
        self.assertFalse(list((done / "data").glob("custom.sqlite3*")))
        self.assertTrue((done / "club_tools.sqlite3").is_file())

    def test_production_schema_and_restore_reopen(self):
        from app.db import init_db

        init_db(self.source)
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("INSERT INTO clients(id) VALUES(1)")
            db.execute("INSERT INTO jackcoin_ledger(client_id,amount,operation_type,source_type,idempotency_key)"
                       " VALUES(1,23,'test','test','synthetic')")
            db.commit()
        done = self.invoke()
        restored = self.root / "isolated.sqlite3"
        restored.write_bytes((done / "club_tools.sqlite3").read_bytes())
        init_db(restored)
        with closing(sqlite3.connect(restored)) as db:
            self.assertEqual(db.execute("SELECT SUM(amount) FROM jackcoin_ledger").fetchone(), (23,))
            self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())

    def test_rotation_needs_another_verified_recent_copy(self):
        from datetime import datetime, timedelta, timezone

        self.seed()
        recent = self.archive / (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y%m%dT%H%M%SZ")
        recent.mkdir()
        (recent / "club_tools.sqlite3").write_bytes(self.source.read_bytes())
        self.invoke()
        self.assertTrue(recent.exists())
        self.assertFalse(self.previous.exists())
