"""Independent, fixed-purpose deployment worker for the isolated ops bot.

No model/tool calls. Telegram only writes owner-approved, pinned requests to
SQLite; this worker alone performs a finite set of validated git/systemd steps.
Run as its separate root-owned systemd oneshot service, never in the bot process.
"""

from __future__ import annotations

import argparse
import os
import pwd
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from .core import Store
from .releases import ReleaseDesk


BRANCH = "feature/hj-ops-agent-pilot-20261201"
TRUSTED_ORIGINS = (
    "https://github.com/AIestimGRO/hi-jack-admin-helper-mvp.git",
    "https://github.com/AIestimGRO/hi-jack-admin-helper-mvp",
    "git@github.com:AIestimGRO/hi-jack-admin-helper-mvp.git",
)
_SHA = re.compile(r"[0-9a-f]{40}")


class UpdateError(RuntimeError):
    """Safe user-visible failure; do not include subprocess output or secrets."""


def restore_sqlite_permissions(database: Path) -> None:
    """Root's SQLite connection must not leave root-owned WAL files for hjops."""
    database = Path(database)
    identity = database.stat()
    for path in (database, Path(str(database) + "-wal"), Path(str(database) + "-shm")):
        try:
            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            continue
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise UpdateError("Unexpected SQLite sidecar file type")
            if os.geteuid() == 0:
                os.fchown(descriptor, identity.st_uid, identity.st_gid)
            os.fchmod(descriptor, 0o600)
        finally:
            os.close(descriptor)


class SystemdService:
    NAME = "hi-jack-ops-agent-test.service"

    def _action(self, action: str) -> subprocess.CompletedProcess:
        result = subprocess.run(["systemctl", action, self.NAME], capture_output=True,
                                text=True, timeout=30, check=False)
        if result.returncode:
            raise UpdateError(f"systemctl {action} failed; see journalctl")
        return result

    def stop(self) -> None:
        self._action("stop")

    def start(self) -> None:
        self._action("start")

    def healthy(self) -> bool:
        for _ in range(3):
            time.sleep(2)
            result = subprocess.run(["systemctl", "is-active", "--quiet", self.NAME],
                                    capture_output=True, timeout=15, check=False)
            if result.returncode:
                return False
        return True


class RepoUpdater:
    def __init__(self, repo: Path, database: Path, *, service=None,
                 trusted_origins: tuple[str, ...] = TRUSTED_ORIGINS,
                 python: str | None = None):
        self.repo = Path(repo).resolve()
        self.database = Path(database).resolve()
        self.service = service or SystemdService()
        self.trusted_origins = trusted_origins
        self.python = python or str(self.repo / ".venv" / "bin" / "python")

    def _run(self, argv: list[str], *, cwd: Path | None = None,
             timeout: int = 120, sandbox_tests: bool = False) -> str:
        env = (
            {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp",
             "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
            if sandbox_tests else os.environ.copy()
        )
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        options = {}
        if sandbox_tests and os.geteuid() == 0:
            unprivileged = pwd.getpwnam("nobody")

            def drop_privileges() -> None:
                os.setgroups([])
                os.setgid(unprivileged.pw_gid)
                os.setuid(unprivileged.pw_uid)

            options["preexec_fn"] = drop_privileges
        try:
            result = subprocess.run(argv, cwd=cwd or self.repo, env=env,
                                    text=True, capture_output=True, timeout=timeout,
                                    check=False, **options)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise UpdateError(f"{Path(argv[0]).name} invocation failed: {type(exc).__name__}") from None
        if result.returncode:
            raise UpdateError(f"{Path(argv[0]).name} step failed ({argv[1] if len(argv)>1 else 'run'})")
        return result.stdout.strip()

    def _git(self, *args: str) -> str:
        return self._run(["git", *args])

    def _preflight(self) -> str:
        if self._git("remote", "get-url", "origin") not in self.trusted_origins:
            raise UpdateError("Untrusted GitHub origin; deployment refused")
        if self._git("status", "--porcelain"):
            raise UpdateError("Local Git checkout is dirty; deployment refused")
        branch = self._git("branch", "--show-current")
        if branch != BRANCH:
            raise UpdateError("Wrong checked-out branch; deployment refused")
        return self._git("rev-parse", "HEAD")

    def _fetch_target(self) -> str:
        self._git("fetch", "--no-tags", "origin",
                  f"refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}")
        target = self._git("rev-parse", f"refs/remotes/origin/{BRANCH}")
        if not _SHA.fullmatch(target):
            raise UpdateError("GitHub returned an invalid commit identifier")
        return target

    def check(self) -> tuple[str | None, str]:
        current = self._preflight()
        target = self._fetch_target()
        if current == target:
            return None, "Current version already installed"
        self._run(["git", "merge-base", "--is-ancestor", current, target])
        title = self._git("log", "-1", "--format=%s", target).splitlines()[0][:150]
        return target, title

    def _stage_and_test(self, target: str) -> None:
        # A separate checkout avoids modifying the live bot until tests pass.
        with tempfile.TemporaryDirectory(prefix="hjops-release-") as tmp:
            # Candidate tests run as 'nobody' (not root and not the SQLite-owning bot).
            # Only the staged source code is exposed; live DB and env files stay private.
            if os.geteuid() == 0:
                os.chmod(tmp, 0o755)
            path = Path(tmp) / "source"
            self._git("worktree", "add", "--detach", str(path), target)
            try:
                if os.geteuid() == 0:
                    # The unit's UMask=0077 makes the root-owned checkout 0700/0600.
                    # Grant read/traverse permission ONLY to this disposable public
                    # source tree; secrets and the live repo remain inaccessible.
                    self._run(["chmod", "-R", "a+rX", str(path)])
                self._run(
                    [self.python, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                     *sorted(str(p.relative_to(path)) for p in (path / "tests").glob("test_ops_*.py"))],
                    cwd=path, timeout=240, sandbox_tests=True,
                )
            except UpdateError:
                raise UpdateError("Candidate tests failed; running bot unchanged") from None
            finally:
                self._git("worktree", "remove", "--force", str(path))

    def _backup(self, old_sha: str) -> Path:
        backup_dir = self.database.parent / "backups"
        backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=f"hjops-pre-{old_sha[:12]}-", suffix=".sqlite",
                                    dir=backup_dir)
        os.close(fd)
        destination = Path(name)
        source_db = sqlite3.connect(self.database)
        target_db = sqlite3.connect(destination)
        try:
            if source_db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise UpdateError("Source SQLite integrity check failed")
            source_db.backup(target_db)
            if target_db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise UpdateError("Backup SQLite integrity check failed")
        finally:
            source_db.close()
            target_db.close()
        return destination

    def apply(self, target: str) -> str:
        if not _SHA.fullmatch(target):
            raise UpdateError("Invalid approved SHA")
        previous = self._preflight()
        observed = self._fetch_target()
        if observed != target:
            raise UpdateError("Remote branch changed after approval; request a fresh preview")
        if previous == target:
            return "Версия уже установлена."
        self._run(["git", "merge-base", "--is-ancestor", previous, target])
        self._stage_and_test(target)
        backup = self._backup(previous)
        stopped = False
        changed = False
        try:
            self.service.stop()
            stopped = True
            self._git("merge", "--ff-only", target)
            changed = True
            restore_sqlite_permissions(self.database)
            self.service.start()
            if not self.service.healthy():
                raise UpdateError("Bot failed post-update health check")
            with sqlite3.connect(self.database) as con:
                if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise UpdateError("SQLite integrity check failed after installation")
        except Exception as exc:
            rollback_ok = True
            if changed:
                try:
                    self._git("switch", "--detach", previous)
                except UpdateError:
                    rollback_ok = False
            if stopped:
                try:
                    restore_sqlite_permissions(self.database)
                    self.service.start()
                    rollback_ok &= bool(self.service.healthy())
                except Exception:
                    rollback_ok = False
            status = "rollback restored previous version" if rollback_ok else "rollback NEEDS MANUAL HELP"
            raise UpdateError(f"Installation failed; {status}; see journalctl") from None
        return f"Готово: {target[:12]}. Backup: {backup}"


class ReleaseWorker:
    def __init__(self, store: Store, desk: ReleaseDesk, repo: RepoUpdater):
        self.store = store
        self.desk = desk
        self.repo = repo

    def run_once(self) -> bool:
        request = self.store.conn.execute(
            "SELECT id,status,candidate_sha,requested_by FROM release_requests "
            "WHERE status IN ('approved','check_pending') "
            "ORDER BY CASE status WHEN 'approved' THEN 0 ELSE 1 END,id LIMIT 1"
        ).fetchone()
        if request is None:
            return False
        request_id = int(request["id"])
        if request["requested_by"] != self.desk.settings.owner_user_id:
            with self.store.conn:
                self.desk.finish(request_id, "failed", "Отказано: недоверенный Telegram ID владельца")
            return True
        if request["status"] == "check_pending":
            try:
                target, title = self.repo.check()
            except UpdateError as exc:
                with self.store.conn:
                    self.desk.finish(request_id, "failed", str(exc))
                return True
            with self.store.conn:
                if target is None:
                    self.desk.finish(request_id, "up_to_date", "Текущая версия уже актуальна.")
                else:
                    self.desk.preview(request_id, target, title)
            return True

        with self.store.conn:
            updated = self.store.conn.execute(
                "UPDATE release_requests SET status='installing',updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status='approved'", (request_id,),
            )
        if not updated.rowcount:
            return False
        try:
            result = self.repo.apply(str(request["candidate_sha"]))
            final_status = "succeeded"
        except Exception as exc:
            final_status = "failed"
            result = str(exc) if isinstance(exc, UpdateError) else "Unexpected updater error; see journalctl"
        with self.store.conn:
            self.desk.finish(request_id, final_status, result)
        return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Isolated Hi, Jack Ops release worker")
    parser.add_argument("--once", action="store_true", required=True)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--owner-id", required=True, type=int)
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("Release worker must be run only by the independent root systemd service")
    store = Store(args.database)
    restore_sqlite_permissions(args.database)
    settings = SimpleNamespace(owner_user_id=args.owner_id, updates_enabled=True)
    desk = ReleaseDesk(settings, store)
    worker = ReleaseWorker(store, desk, RepoUpdater(args.repo, args.database))
    try:
        worker.run_once()
    finally:
        restore_sqlite_permissions(args.database)


if __name__ == "__main__":
    main()
