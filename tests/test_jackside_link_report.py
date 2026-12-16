"""Synthetic SQLite copies only. Never read a configured JACKSIDE database."""
import contextlib
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import jackside_link_report as report


class LinkReport(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "synthetic #1.sqlite"
        self.sql("""
            CREATE TABLE clients(id INTEGER PRIMARY KEY, telegram_user_id TEXT,
                telegram_id TEXT, app_user_id TEXT);
            CREATE TABLE member_accounts(id INTEGER PRIMARY KEY, client_id INTEGER,
                session_version INTEGER, is_active INTEGER, email TEXT,
                email_normalized TEXT, email_verified_at TEXT);
        """)

    def sql(self, script):
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            db.executescript(script)

    def add(self, n, tg=None, legacy=None, app=None):
        email = f"synthetic{n}@example.invalid"
        with contextlib.closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO clients VALUES(?,?,?,?)", (n, tg, legacy, app))
            db.execute("INSERT INTO member_accounts VALUES(?,?,1,1,?,?,?)",
                       (100 + n, n, email.upper(), email, "verified"))

    def counts(self):
        result = report.inspect_copy(self.path, now=2000)
        self.assertEqual(sum(result["categories"].values()), result["accounts"])
        return {k: v for k, v in result["categories"].items() if v}

    def test_pre_release_schema_no_writes_or_disclosure(self):
        self.add(1, "123456789")
        self.add(2)
        self.sql("INSERT INTO clients(id) VALUES(3)")
        before = self.path.read_bytes()
        opened = []
        connect = sqlite3.connect

        def check_connect(database, **kwargs):
            self.assertTrue(kwargs["uri"])
            self.assertTrue(database.endswith("?mode=ro&immutable=1"))
            opened.append(database)
            return connect(database, **kwargs)

        with patch.object(report.sqlite3, "connect", check_connect):
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(report.main([str(self.path)]), 0)
        self.assertEqual(len(opened), 1)
        result = json.loads(stdout.getvalue())
        self.assertEqual(result["accounts"], 2)
        self.assertEqual(result["signals"]["active_verified_email"], 2)
        self.assertEqual(result["clients_without_account"], 1)
        self.assertEqual(result["categories"]["email_only"], 1)
        self.assertEqual(result["categories"]["email_matching_tg"], 1)
        self.assertEqual(result["categories"]["auto_candidate"], 0)
        for text in ("123456789", "synthetic", "@", "verified_at", str(self.path)):
            self.assertNotIn(text, stdout.getvalue())
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), before)

    def test_quiz_archive_and_consumed_old_code_are_not_provenance(self):
        self.add(1, "123456789", "123456789")
        self.sql("""
            CREATE TABLE quiz_attempts(client_id INTEGER, identity_method TEXT);
            INSERT INTO quiz_attempts VALUES(1,'telegram'),(1,'telegram');
            CREATE TABLE telegram_legacy_identity_archive(client_id INTEGER);
            INSERT INTO telegram_legacy_identity_archive VALUES(1);
            CREATE TABLE miniapp_link_proofs(client_id INTEGER, account_id INTEGER, consumed_at INTEGER);
            INSERT INTO miniapp_link_proofs VALUES(1,101,17);
        """)
        self.assertEqual(self.counts(), {"email_matching_tg": 1})
        signals = report.inspect_copy(self.path)["signals"]
        for key in ("quiz_telegram", "archived_subject", "old_proof_consumed", "unproven_tg"):
            self.assertEqual(signals[key], 1)

    def test_exact_oidc_snapshot_only(self):
        self.add(1, "912")
        digest = hashlib.sha256(json.dumps(
            [101, 1, 1, "verified", "synthetic1@example.invalid", "912", None, None]
        ).encode()).hexdigest()
        self.sql(f"""
            CREATE TABLE miniapp_self_telegram(account_id INTEGER, client_id INTEGER,
                telegram_id TEXT, snapshot TEXT, verified_at INTEGER);
            INSERT INTO miniapp_self_telegram VALUES(101,1,'912','{digest}',1500);
        """)
        self.assertEqual(self.counts(), {"auto_candidate": 1})
        for change in ("session_version=2", "email_verified_at='later'", "id=102"):
            self.sql(f"UPDATE member_accounts SET id=101, session_version=1, email_verified_at='verified';"
                     f"UPDATE member_accounts SET {change}")
            self.assertEqual(self.counts(), {"email_matching_tg": 1})
        self.sql("UPDATE member_accounts SET id=101; UPDATE clients SET telegram_user_id='913'")
        self.assertEqual(self.counts(), {"email_matching_tg": 1})

    def test_duplicate_legacy_or_out_of_range_ids_block_auto_and_email(self):
        self.add(1, "120")
        self.add(2, "121", "120")
        self.add(3, None, "122")
        self.add(4, "0123")
        self.add(5, str(2**52))
        self.add(6, None, None, "occupied")
        self.add(7, "127")
        self.sql("INSERT INTO clients(id,telegram_user_id) VALUES(8,'127')")
        self.assertEqual(self.counts(), {"conflict": 7})

    def test_unavailable_addresses_and_inconsistent_sources(self):
        for i in range(1, 9):
            self.add(i)
        self.sql("""
            UPDATE member_accounts SET is_active=0 WHERE client_id=1;
            UPDATE member_accounts SET email_verified_at='  ' WHERE client_id=2;
            UPDATE member_accounts SET email='a@b.c' WHERE client_id=3;
            UPDATE member_accounts SET email='a,b@b.c', email_normalized='a,b@b.c' WHERE client_id=4;
            UPDATE member_accounts SET email='synthetic5@example.invalid',
                email_normalized='synthetic5@example.invalid' WHERE client_id=6;
            DELETE FROM clients WHERE id=7;
            UPDATE member_accounts SET session_version=0 WHERE client_id=8;
        """)
        self.assertEqual(self.counts(), {
            "inactive": 1, "unverified_email": 1, "invalid_email": 2, "conflict": 4,
        })

    def test_prior_links_and_phone_receipts_are_separate(self):
        for i in range(1, 7):
            self.add(i)
        self.sql("""
            CREATE TABLE miniapp_native_bindings(client_id INTEGER, account_id INTEGER);
            INSERT INTO miniapp_native_bindings VALUES(1,101);
            CREATE TABLE miniapp_native_revocations(client_id INTEGER, account_id INTEGER);
            INSERT INTO miniapp_native_revocations VALUES(2,102);
            CREATE TABLE miniapp_phone_receipts(client_id INTEGER, account_id INTEGER, telegram_id TEXT);
            INSERT INTO miniapp_phone_receipts VALUES(3,103,'909');
            CREATE TABLE miniapp_self_links(client_id INTEGER, account_id INTEGER, telegram_id TEXT,
                created INTEGER, confirmed INTEGER);
            INSERT INTO miniapp_self_links VALUES(4,104,NULL,900,930),
                (5,105,NULL,1401,NULL), (6,106,NULL,1400,NULL);
        """)
        self.assertEqual(self.counts(), {
            "legacy_binding": 2, "legacy_receipt_review": 1, "self_confirmed": 1,
            "reserved": 1, "email_only": 1,
        })

    def test_foreign_telegram_reservation_blocks_candidate(self):
        self.add(1, "909")
        self.sql("""
            CREATE TABLE miniapp_self_links(client_id INTEGER, account_id INTEGER, telegram_id TEXT,
                created INTEGER, confirmed INTEGER);
            INSERT INTO miniapp_self_links VALUES(2,102,'909',1700,NULL);
        """)
        self.assertEqual(self.counts(), {"conflict": 1})

    def test_empty_snapshot_and_malformed_optional_evidence(self):
        self.assertEqual(self.counts(), {})
        self.add(1, "1234")
        self.sql("CREATE TABLE miniapp_self_telegram(telegram_id TEXT)")
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(report.main([str(self.path)]), 2)
        self.assertEqual(json.loads(stdout.getvalue()), {"error": "invalid_snapshot"})

    def test_invalid_missing_or_incomplete_copies_fail_without_details(self):
        missing = self.path.with_name("private-test-name.sqlite")
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(str(self.path) + suffix)
            sidecar.touch()
            with self.assertRaises(ValueError):
                report.inspect_copy(self.path)
            sidecar.unlink()
        self.sql("DROP TABLE member_accounts")
        for args in ([], [str(missing)], [str(self.path)], [str(self.path), "--apply"]):
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(report.main(args), 2)
            self.assertEqual(json.loads(stdout.getvalue()), {"error": "invalid_snapshot"})
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
