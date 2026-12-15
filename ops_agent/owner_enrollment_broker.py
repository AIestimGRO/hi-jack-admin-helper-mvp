"""Explicit, two-party owner enrollment protocol.

The OAuth adapter can create a short-lived proposal, never approve one. The
private administrative adapter can inspect a proposal and submit an independent
signature over its exact canonical operation. No bearer token leaves memory.
No production trust anchor or automatic enrollment is configured here.
"""
from contextlib import closing
from dataclasses import asdict, dataclass, field
import base64
import hashlib
import re
import secrets
import sqlite3
import threading
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .owner_core import CoreRejected, identity_hash
from .owner_enrollment import BindingAdministration, BindingOperation, SCOPE, MAX_TTL
from .owner_mcp import JWTVerifier

PENDING_LIMIT = 32
REQUEST_PATTERN = re.compile(r"[A-Za-z0-9_-]{32}")


@dataclass(frozen=True)
class Pending:
    operation: BindingOperation
    credential: str | None = field(repr=False)


class EnrollmentBroker:
    """Single-process, bounded volatile rendezvous, no ambient approval."""

    def __init__(self, settings, verifier, administrator_public_key):
        if (not isinstance(verifier, JWTVerifier) or verifier.config.writes
                or not isinstance(administrator_public_key, Ed25519PublicKey)
                or not settings.database_path.is_file()):
            raise CoreRejected("enrollment_configuration_invalid")
        self.settings = settings
        self.verifier = verifier
        self.admin_key = administrator_public_key
        self.pending = {}
        self.lock = threading.RLock()

    def _connect(self):
        # Never create a new OPS database or perform unrelated Store migrations.
        db = sqlite3.connect(self.settings.database_path.resolve().as_uri() + '?mode=rw', uri=True)
        db.execute('PRAGMA foreign_keys=ON')
        return db

    def discard_expired(self):
        with self.lock:
            self._prune(int(time.time()))

    def _prune(self, now):
        for key in list(self.pending):
            if self.pending[key].operation.expires <= now:
                del self.pending[key]

    def _proposal(self, action, identity, client, version, credential, expires):
        now = int(time.time())
        self._prune(now)
        if len(self.pending) >= PENDING_LIMIT:
            raise CoreRejected("enrollment_capacity")
        if expires <= now:
            raise CoreRejected("enrollment_proof_expired")
        request_id = secrets.token_urlsafe(24)
        op = BindingOperation(request_id, action, identity,
                              self.settings.owner_user_id, self.verifier.config.issuer,
                              self.verifier.config.resource, client, SCOPE, version,
                              now, min(now + MAX_TTL, expires))
        if request_id in self.pending:
            raise CoreRejected("enrollment_request_conflict")
        self.pending[request_id] = Pending(op, credential)
        return self._preview(op)

    @staticmethod
    def _preview(op):
        return {"operation": asdict(op),
                "fingerprint": hashlib.sha256(op.message()).hexdigest(),
                "signature_message": base64.b64encode(op.message()).decode("ascii")}

    def request(self, credential):
        """Called only with the verified bearer from a real MCP request."""
        data, scopes = self.verifier.decode(credential)
        now = int(time.time())
        if SCOPE not in scopes or not 0 <= now-data["iat"] <= 300:
            raise CoreRejected("enrollment_proof_invalid")
        identity = identity_hash(self.verifier.identity(credential))
        with self.lock:
            self._prune(now)
            with closing(self._connect()) as db:
                if db.execute("SELECT 1 FROM owner_adapter_bindings WHERE identity_hash=? "
                              "OR (channel='chatgpt' AND active=1)", (identity,)).fetchone():
                    raise CoreRejected("enrollment_binding_conflict")
            for pending in self.pending.values():
                op = pending.operation
                if op.action == "register" and op.identity == identity and op.client == data["client_id"]:
                    # Keep the original proof and expiration, not a silently extended request.
                    return {"request_id": op.request_id, "fingerprint": self._preview(op)["fingerprint"],
                            "expires": op.expires, "status": "awaiting_independent_approval"}
            preview = self._proposal("register", identity, data["client_id"], 0,
                                     credential, min(data["exp"], data["iat"]+301))
            op = preview["operation"]
            return {"request_id": op["request_id"], "fingerprint": preview["fingerprint"],
                    "expires": op["expires"], "status": "awaiting_independent_approval"}

    def preview(self, request_id):
        """Private administrative surface only; never returns the bearer."""
        with self.lock:
            return self._preview(self._lookup(request_id).operation)

    def request_revocation(self, binding_id):
        """Private administrative surface; prepares but does not revoke."""
        if type(binding_id) is not int or not 0 < binding_id < 2**63:
            raise CoreRejected("enrollment_binding_invalid")
        with self.lock:
            with closing(self._connect()) as db:
                row = db.execute(
                    "SELECT identity_hash,owner_id,channel,scopes,active,version "
                    "FROM owner_adapter_bindings WHERE id=?", (binding_id,)).fetchone()
            if (not row or row[1] != self.settings.owner_user_id
                    or row[2] != "chatgpt" or row[3] != '["mission:read"]' or row[4] != 1):
                raise CoreRejected("enrollment_binding_conflict")
            # For revocation there is no bearer. A deployment with more than
            # one client must use a reviewed explicit client binding contract.
            if len(self.verifier.config.clients) != 1:
                raise CoreRejected("enrollment_client_ambiguous")
            return self._proposal("revoke", row[0], next(iter(self.verifier.config.clients)),
                                  row[5], None, int(time.time())+MAX_TTL)

    def _lookup(self, request_id):
        self._prune(int(time.time()))
        if not isinstance(request_id, str) or not REQUEST_PATTERN.fullmatch(request_id):
            raise CoreRejected("enrollment_request_invalid")
        pending = self.pending.get(request_id)
        if pending is None:
            raise CoreRejected("enrollment_request_absent_or_expired")
        return pending

    def apply(self, request_id, signature):
        """Private admin path only. No signing key is present in this process."""
        if not isinstance(signature, bytes) or len(signature) != 64:
            raise CoreRejected("administrative_authorization_invalid")
        with self.lock:
            pending = self._lookup(request_id)
            with closing(self._connect()) as db:
                service = BindingAdministration(db, self.settings.owner_user_id,
                                                self.verifier, self.admin_key)
                result = service.apply(pending.operation, signature, credential=pending.credential)
            # Do not keep a successful credential. The durable receipt is authoritative.
            del self.pending[request_id]
            return {**result, "request_id": request_id,
                    "fingerprint": self._preview(pending.operation)["fingerprint"]}

    def receipt(self, request_id):
        """Private status/reconciliation after uncertain response or restart."""
        if not isinstance(request_id, str) or not REQUEST_PATTERN.fullmatch(request_id):
            raise CoreRejected("enrollment_request_invalid")
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT r.operation_hash,r.binding_id,r.binding_version,r.action,r.created,"
                "b.active,b.version FROM owner_binding_admin_receipts r "
                "JOIN owner_adapter_bindings b ON b.id=r.binding_id WHERE r.request_id=?",
                (request_id,)).fetchone()
        if row is None:
            return {"request_id": request_id, "status": "no_committed_receipt"}
        return {"request_id": request_id, "status": "committed", "fingerprint": row[0],
                "binding_id": row[1], "version": row[2], "action": row[3],
                "created": row[4], "current_active": bool(row[5]), "current_version": row[6]}
