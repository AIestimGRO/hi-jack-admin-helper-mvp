"""Optional dual-listener enrollment service, disabled in the existing runtime.

The administrator listener is a filesystem-restricted Unix socket, never TCP.
An independently provisioned root-owned public trust key is mandatory. The
private signing key must stay outside the service. No live configuration is
included and the normal owner_mcp entry point remains unchanged.
"""
import asyncio
from contextlib import closing, contextmanager
import os
from pathlib import Path
import signal
import socket
import sqlite3
import stat

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
import uvicorn

from .core import Settings
from .owner_enrollment import install_audit_schema
from .owner_enrollment_admin import build_admin_app
from .owner_enrollment_broker import EnrollmentBroker
from .owner_mcp import OAuthConfig, JWTVerifier, build_app


def load_admin_public_key(path):
    path = Path(path)
    if not path.is_absolute():
        raise ValueError("absolute administrator public key path required")
    # The entire trust path must be controlled by the local administrator.
    for parent in path.parents:
        info = parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022):
            raise ValueError("administrator trust directory unsafe")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022 or not 1 <= info.st_size <= 4096):
            raise ValueError("administrator public key unsafe")
        key = serialization.load_pem_public_key(file.read(4097))
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("independent Ed25519 administrator public key required")
    return key


def prepare_schema(path):
    """Explicit additive migration only, against an existing reviewed DB."""
    path = Path(path)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            expected = {"id", "identity_hash", "channel", "owner_id", "scopes", "active", "version"}
            cols = {row[1] for row in db.execute("PRAGMA table_info(owner_adapter_bindings)")}
            if cols != expected:
                raise ValueError("existing owner binding schema required")
            install_audit_schema(db)
            cols = {row[1] for row in db.execute("PRAGMA table_info(owner_binding_admin_receipts)")}
            if cols != {"request_id", "operation_hash", "binding_id", "binding_version", "action", "created"}:
                raise ValueError("administrator receipt schema mismatch")


@contextmanager
def private_socket(path):
    path = Path(path)
    if not path.is_absolute() or path.parent.resolve() != path.parent:
        raise ValueError("absolute non-symlink private socket directory required")
    info = path.parent.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("private socket directory must be service-owned mode 0700")
    # Never unlink an existing path, including a stale socket from a crash.
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    bound = None
    try:
        old_umask = os.umask(0o077)
        try:
            sock.bind(str(path))
        finally:
            os.umask(old_umask)
        info = path.lstat()
        bound = (info.st_dev, info.st_ino)
        os.chmod(path, 0o600)
        sock.listen(16)
        sock.setblocking(False)
        yield sock
    finally:
        sock.close()
        if bound is not None:
            try:
                info = path.lstat()
                if stat.S_ISSOCK(info.st_mode) and (info.st_dev, info.st_ino) == bound:
                    path.unlink()
            except FileNotFoundError:
                pass


class ManagedServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        # The top-level lifecycle coordinates both listeners.
        yield


async def serve_pair(public_app, admin_app, broker, port, sock):
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("invalid private MCP port")
    common = dict(access_log=False, proxy_headers=False, server_header=False,
                  timeout_keep_alive=5, timeout_graceful_shutdown=5)
    public = ManagedServer(uvicorn.Config(public_app, host="127.0.0.1", port=port, **common))
    admin = ManagedServer(uvicorn.Config(admin_app, lifespan="off", limit_concurrency=32, **common))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    async def janitor():
        while not stop.is_set():
            await asyncio.sleep(1)
            broker.discard_expired()

    tasks = [asyncio.create_task(public.serve()),
             asyncio.create_task(admin.serve(sockets=[sock])),
             asyncio.create_task(janitor())]
    wait_stop = asyncio.create_task(stop.wait())
    try:
        done, _ = await asyncio.wait([*tasks, wait_stop], return_when=asyncio.FIRST_COMPLETED)
        if wait_stop not in done:
            for task in done:
                task.result()
            raise RuntimeError("enrollment listener stopped unexpectedly")
    finally:
        stop.set()
        public.should_exit = admin.should_exit = True
        wait_stop.cancel()
        tasks[2].cancel()
        await asyncio.gather(*tasks, wait_stop, return_exceptions=True)
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)


def main():
    if (os.geteuid() == 0
            or os.environ.get("HJOPS_OWNER_MCP_ENABLED") != "true"
            or os.environ.get("HJOPS_OWNER_ENROLLMENT_ENABLED") != "true"
            or os.environ.get("HJOPS_OWNER_MCP_WRITES") == "true"):
        raise RuntimeError("enrollment must be explicitly enabled read-only as a non-root service")
    settings = Settings.from_env()
    config = OAuthConfig(
        os.environ["HJOPS_OWNER_MCP_ISSUER"], os.environ["HJOPS_OWNER_MCP_RESOURCE"],
        Path(os.environ["HJOPS_OWNER_MCP_PUBLIC_KEY_FILE"]).read_bytes(),
        frozenset(c.strip() for c in os.environ["HJOPS_OWNER_MCP_CLIENTS"].split(",") if c.strip()),
    )
    if len(config.clients) != 1:
        raise ValueError("single reviewed OAuth client required")
    key = load_admin_public_key(os.environ["HJOPS_OWNER_ENROLLMENT_ADMIN_PUBLIC_KEY_FILE"])
    port = int(os.environ["HJOPS_OWNER_MCP_PORT"])
    if not 1024 <= port <= 65535:
        raise ValueError("invalid private MCP port")
    broker = EnrollmentBroker(settings, JWTVerifier(config), key)
    public = build_app(settings, config, loopback_port=port, enrollment_broker=broker)
    admin = build_admin_app(broker)
    with private_socket(os.environ["HJOPS_OWNER_ENROLLMENT_ADMIN_SOCKET"]) as sock:
        prepare_schema(settings.database_path)
        asyncio.run(serve_pair(public, admin, broker, port, sock))


if __name__ == "__main__":
    main()
