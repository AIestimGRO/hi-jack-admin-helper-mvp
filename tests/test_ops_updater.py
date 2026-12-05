"""Pinned and owner-approved deployments, without contacting real servers."""

from __future__ import annotations

import tempfile
import os
import subprocess
import sys
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch

from ops_agent.ai import Finding
from ops_agent.core import OperationsAgent, Settings, Store
from ops_agent.releases import ReleaseDesk
from ops_agent.update_worker import RepoUpdater, UpdateError, ReleaseWorker, restore_sqlite_permissions


class Analyzer:
    def analyze(self, text: str, *, strategic: bool = False) -> Finding:
        return Finding(False, "", "operations", "normal")


def owner(update_id: int, text: str) -> dict:
    return {"update_id": update_id, "message": {
        "message_id": update_id,
        "chat": {"id": 101, "type": "private"},
        "from": {"id": 101, "is_bot": False}, "text": text,
    }}


def click(update_id: int, sender: int, chat: int, data: str) -> dict:
    return {"update_id": update_id, "callback_query": {
        "id": "cb-" + str(update_id),
        "from": {"id": sender, "is_bot": False},
        "message": {"message_id": update_id,
                    "chat": {"id": chat, "type": "private" if chat > 0 else "group"}},
        "data": data,
    }}


class ReleaseDeskTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = Settings(owner_user_id=101,
                                 operations_chat_ids=frozenset({-1001}),
                                 database_path=Path(self.temp.name) / "ops.sqlite",
                                 sending_enabled=True, updates_enabled=True)
        self.store = Store(self.settings.database_path)
        self.agent = OperationsAgent(self.settings, self.store, analyzer=Analyzer())

    def test_owner_update_creates_a_single_pending_check(self):
        self.agent.process(owner(1, "🔄 Обновления"))
        self.agent.process(owner(1, "🔄 Обновления"))
        self.assertEqual(self.store.conn.execute(
            "SELECT COUNT(*) FROM release_requests"
        ).fetchone()[0], 1)
        row = self.store.conn.execute("SELECT status,candidate_sha FROM release_requests").fetchone()
        self.assertEqual(row["status"], "check_pending")
        self.assertIsNone(row["candidate_sha"])

    def test_second_check_is_refused_while_one_is_pending(self):
        self.agent.process(owner(1, "/update"))
        self.agent.process(owner(2, "/update"))
        self.assertEqual(self.store.conn.execute(
            "SELECT COUNT(*) FROM release_requests"
        ).fetchone()[0], 1)

    def test_confirmation_is_exact_id_owner_only_and_idempotent(self):
        self.agent.process(owner(1, "/update"))
        request = self.store.conn.execute("SELECT id FROM release_requests").fetchone()[0]
        with self.store.conn:
            self.store.conn.execute(
                "UPDATE release_requests SET status='awaiting_approval',candidate_sha=? WHERE id=?",
                ("a" * 40, request),
            )
        self.agent.process(click(2, 999, 999, f"hj:release:confirm:{request}"))
        self.agent.process(click(3, 101, -1001, f"hj:release:confirm:{request}"))
        self.assertEqual(self.store.conn.execute(
            "SELECT status FROM release_requests WHERE id=?", (request,)
        ).fetchone()[0], "awaiting_approval")
        self.agent.process(click(4, 101, 101, f"hj:release:confirm:{request}"))
        self.agent.process(click(5, 101, 101, f"hj:release:confirm:{request}"))
        self.assertEqual(self.store.conn.execute(
            "SELECT status FROM release_requests WHERE id=?", (request,)
        ).fetchone()[0], "approved")
        self.assertEqual(self.store.conn.execute(
            "SELECT COUNT(*) FROM audit WHERE event_type='release_approved'"
        ).fetchone()[0], 1)

    def test_cancel_does_not_permit_subsequent_approval(self):
        self.agent.process(owner(1, "/update"))
        with self.store.conn:
            self.store.conn.execute("UPDATE release_requests SET status='awaiting_approval',candidate_sha=?",
                                    ("b" * 40,))
        self.agent.process(click(2, 101, 101, "hj:release:cancel:1"))
        self.agent.process(click(3, 101, 101, "hj:release:confirm:1"))
        self.assertEqual(self.store.conn.execute(
            "SELECT status FROM release_requests WHERE id=1"
        ).fetchone()[0], "cancelled")

    def test_disabled_by_default_does_not_create_release_requests(self):
        settings = Settings(owner_user_id=101, operations_chat_ids=frozenset({-1001}),
                            database_path=self.settings.database_path,
                            sending_enabled=True)
        agent = OperationsAgent(settings, self.store, analyzer=Analyzer())
        agent.process(owner(10, "/update"))
        self.assertEqual(self.store.conn.execute(
            "SELECT COUNT(*) FROM release_requests"
        ).fetchone()[0], 0)
        last = self.store.conn.execute(
            "SELECT text FROM outgoing WHERE event_key='owner-response:10'"
        ).fetchone()[0]
        self.assertIn("отключено", last)

    def test_updater_restores_private_permissions_for_sqlite_sidecars(self):
        path = self.settings.database_path
        sidecar = Path(str(path) + "-shm")
        self.assertTrue(sidecar.exists())
        os.chmod(sidecar, 0o666)
        restore_sqlite_permissions(path)
        self.assertEqual(sidecar.stat().st_mode & 0o777, 0o600)
        self.assertEqual(sidecar.stat().st_uid, path.stat().st_uid)


def git(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True,
                            check=True, timeout=30)
    return result.stdout.strip()


class Service:
    def __init__(self):
        self.started = 0
        self.stopped = 0
        self.health = [True]

    def stop(self):
        self.stopped += 1

    def start(self):
        self.started += 1

    def healthy(self):
        return self.health.pop(0) if len(self.health) > 1 else self.health[0]


class RepoUpdaterTest(unittest.TestCase):
    """Git commands are real; no network, systemd, root writes or external service."""

    branch = "feature/hj-ops-agent-pilot-20261201"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.seed = self.root / "seed"
        self.remote = self.root / "remote.git"
        self.repo = self.root / "installed"
        git("init", "-b", self.branch, str(self.seed))
        git("config", "user.name", "CI Fixture", cwd=self.seed)
        git("config", "user.email", "ci@example.invalid", cwd=self.seed)
        (self.seed / "tests").mkdir()
        (self.seed / "tests" / "test_ops_probe.py").write_text(
            "import unittest\nclass Probe(unittest.TestCase):\n"
            " def test_sanity(self): self.assertTrue(True)\n", encoding="utf-8"
        )
        git("add", ".", cwd=self.seed)
        git("commit", "-m", "initial", cwd=self.seed)
        git("clone", "--bare", str(self.seed), str(self.remote))
        git("clone", "--branch", self.branch, str(self.remote), str(self.repo))
        git("remote", "add", "origin", str(self.remote), cwd=self.seed)
        self.previous_sha = git("rev-parse", "HEAD", cwd=self.repo)
        self.db = self.root / "ops.sqlite"
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE original(id INTEGER PRIMARY KEY, label TEXT)")
        con.execute("INSERT INTO original(label) VALUES('preserve')")
        con.commit()
        con.close()
        self.service = Service()
        self.worker = RepoUpdater(self.repo, self.db, service=self.service,
                                  trusted_origins=(str(self.remote),),
                                  python=sys.executable)

    def new_version(self, *, broken_test: bool = False) -> str:
        (self.seed / "VERSION").write_text("revision-2", encoding="utf-8")
        if broken_test:
            (self.seed / "tests" / "test_ops_probe.py").write_text(
                "import unittest\nclass Probe(unittest.TestCase):\n"
                " def test_sanity(self): self.assertTrue(False)\n", encoding="utf-8"
            )
        git("add", ".", cwd=self.seed)
        git("commit", "-m", "approved feature update", cwd=self.seed)
        git("push", "origin", self.branch, cwd=self.seed)
        return git("rev-parse", "HEAD", cwd=self.seed)

    def test_check_pins_exact_sha_and_successful_apply_keeps_database(self):
        new_sha = self.new_version()
        candidate, title = self.worker.check()
        self.assertEqual(candidate, new_sha)
        self.assertEqual(title, "approved feature update")
        result = self.worker.apply(candidate)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo), new_sha)
        self.assertIn("Backup", result)
        self.assertEqual(self.service.stopped, 1)
        self.assertEqual(self.service.started, 1)
        con = sqlite3.connect(self.db)
        self.assertEqual(con.execute("SELECT label FROM original").fetchone()[0], "preserve")
        con.close()

    def test_moved_remote_ref_refuses_installation(self):
        target = self.new_version()
        self.assertEqual(self.worker.check()[0], target)
        (self.seed / "another").write_text("unexpected", encoding="utf-8")
        git("add", ".", cwd=self.seed)
        git("commit", "-m", "changed after preview", cwd=self.seed)
        git("push", "origin", self.branch, cwd=self.seed)
        with self.assertRaisesRegex(UpdateError, "changed"):
            self.worker.apply(target)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo), self.previous_sha)
        self.assertEqual(self.service.stopped, 0)

    def test_failed_candidate_tests_never_stop_the_bot(self):
        target = self.new_version(broken_test=True)
        with self.assertRaisesRegex(UpdateError, "tests"):
            self.worker.apply(target)
        self.assertEqual(self.service.stopped, 0)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo), self.previous_sha)

    def test_candidate_worktree_is_readable_to_test_runner_under_private_umask(self):
        """systemd UMask=0077 must not prevent the unprivileged test run."""
        target = self.new_version()
        self.assertEqual(self.worker.check()[0], target)
        original_run = self.worker._run

        def verify_staging(argv, **kwargs):
            if kwargs.get("sandbox_tests"):
                staged = kwargs["cwd"]
                self.assertEqual(staged.stat().st_mode & 0o005, 0o005)
                self.assertEqual((staged / "tests").stat().st_mode & 0o005, 0o005)
                self.assertEqual((staged / "tests" / "test_ops_probe.py").stat().st_mode & 0o004, 0o004)
                return ""
            return original_run(argv, **kwargs)

        previous_umask = os.umask(0o077)
        try:
            with patch.object(self.worker, "_run", side_effect=verify_staging), \
                    patch("ops_agent.update_worker.os.geteuid", return_value=0):
                self.worker._stage_and_test(target)
        finally:
            os.umask(previous_umask)

    def test_restart_failure_rolls_back_running_code(self):
        target = self.new_version()
        self.service.health = [False, True]
        with self.assertRaisesRegex(UpdateError, "rollback"):
            self.worker.apply(target)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo), self.previous_sha)
        self.assertEqual(self.service.started, 2)

    def test_dirty_checkout_or_untrusted_origin_cannot_update(self):
        self.new_version()
        (self.repo / "tests" / "test_ops_probe.py").write_text("owner local edit")
        with self.assertRaisesRegex(UpdateError, "dirty"):
            self.worker.check()
        self.assertEqual(self.service.stopped, 0)
        other = RepoUpdater(self.repo, self.db, service=self.service,
                            trusted_origins=("https://unknown.example/repo",),
                            python=sys.executable)
        with self.assertRaisesRegex(UpdateError, "origin"):
            other.check()

    def test_candidate_tests_cannot_read_the_worker_environment_keys(self):
        (self.seed / "tests" / "test_ops_probe.py").write_text(
            "import unittest,os\nclass Probe(unittest.TestCase):\n"
            " def test_no_secrets(self): self.assertIsNone(os.environ.get('OPENAI_API_KEY'))\n",
            encoding="utf-8",
        )
        target = self.new_version()
        with patch.dict(os.environ, {"OPENAI_API_KEY": "MUST_NOT_REACH_TESTS"}):
            self.worker.apply(target)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo), target)


class ReleaseWorkerTest(RepoUpdaterTest):
    def test_worker_check_then_confirmation_uses_pinned_version(self):
        target = self.new_version()
        settings = Settings(owner_user_id=101,
                            operations_chat_ids=frozenset({-1001}),
                            database_path=self.db, sending_enabled=True,
                            updates_enabled=True)
        store = Store(self.db)
        desk = ReleaseDesk(settings, store)
        with store.conn:
            desk.request(501)
        worker = ReleaseWorker(store, desk, self.worker)
        self.assertTrue(worker.run_once())
        queued = store.conn.execute("SELECT reply_markup_json FROM outgoing "
                                    "WHERE event_key='release-preview:1'").fetchone()[0]
        self.assertIn("hj:release:confirm:1", queued)
        with store.conn:
            self.assertIn("одобрен", desk.decide("confirm", 1))
        self.assertTrue(worker.run_once())
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo), target)
        self.assertEqual(store.conn.execute("SELECT status FROM release_requests").fetchone()[0],
                         "succeeded")

    def test_worker_refuses_release_forged_for_someone_else(self):
        target = self.new_version()
        settings = Settings(owner_user_id=101,
                            operations_chat_ids=frozenset({-1001}),
                            database_path=self.db, sending_enabled=True,
                            updates_enabled=True)
        store = Store(self.db)
        desk = ReleaseDesk(settings, store)
        with store.conn:
            store.conn.execute(
                "INSERT INTO release_requests(source_update_id,requested_by,status,candidate_sha)"
                " VALUES(701,999,'approved',?)", (target,),
            )
        worker = ReleaseWorker(store, desk, self.worker)
        self.assertTrue(worker.run_once())
        self.assertEqual(self.service.stopped, 0)
        self.assertEqual(store.conn.execute("SELECT status FROM release_requests").fetchone()[0],
                         "failed")


if __name__ == "__main__":
    unittest.main()
