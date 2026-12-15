"""Internal administrator-controlled owner binding lifecycle, review candidate.

This module has no MCP tool, HTTP route, CLI, automatic provisioning, or
configured administrative trust anchor. A separately reviewed administrative
adapter must supply its trusted public key and an exact signed authorization.
The application runner and OAuth grant alone are not administrative authority.
"""
from dataclasses import dataclass, asdict
import hashlib
import json
import re
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .owner_core import CoreRejected, identity_hash, REQUEST_ID
from .owner_mcp import JWTVerifier

SCOPE = "mission:read"
MAX_TTL = 120
DOMAIN = b"JACK-OWNER-ADMIN-AUTHORIZATION-V1\x00"


@dataclass(frozen=True)
class BindingOperation:
    request_id: str
    action: str
    identity: str
    owner_id: int
    issuer: str
    resource: str
    client: str
    scope: str
    expected_version: int
    issued: int
    expires: int

    def message(self):
        return DOMAIN + json.dumps(asdict(self), sort_keys=True,
                                   separators=(",", ":"), ensure_ascii=True).encode("ascii")


def install_audit_schema(db):
    """Migration for the administrative adapter, never called by MCP."""
    db.execute("""CREATE TABLE IF NOT EXISTS owner_binding_admin_receipts(
        request_id TEXT PRIMARY KEY, operation_hash TEXT NOT NULL,
        binding_id INTEGER NOT NULL, binding_version INTEGER NOT NULL,
        action TEXT NOT NULL CHECK(action IN ('register','revoke')),
        created INTEGER NOT NULL,
        FOREIGN KEY(binding_id) REFERENCES owner_adapter_bindings(id))""")


class BindingAdministration:
    def __init__(self, db, owner_id, oauth_verifier, administrator_public_key):
        if (type(owner_id) is not int or not 0 < owner_id < 2**63
                or not isinstance(oauth_verifier, JWTVerifier)
                or not isinstance(administrator_public_key, Ed25519PublicKey)
                or oauth_verifier.config.writes):
            raise CoreRejected("administrative_configuration_invalid")
        self.db = db
        self.owner_id = owner_id
        self.verifier = oauth_verifier
        self.admin_key = administrator_public_key

    def _authorize(self, operation, signature, credential):
        c = self.verifier.config
        if (type(operation) is not BindingOperation
                or any(type(v) is not str for v in (
                    operation.request_id, operation.action, operation.identity,
                    operation.issuer, operation.resource, operation.client, operation.scope))
                or not REQUEST_ID.fullmatch(operation.request_id)
                or not re.fullmatch(r"[a-f0-9]{64}", operation.identity)
                or operation.action not in ("register", "revoke")
                or type(operation.owner_id) is not int or operation.owner_id != self.owner_id
                or operation.issuer != c.issuer or operation.resource != c.resource
                or operation.client not in c.clients or operation.scope != SCOPE
                or any(type(v) is not int for v in (
                    operation.expected_version, operation.issued, operation.expires))
                or not 0 <= operation.expected_version < 2**63-1
                or not 0 < operation.expires-operation.issued <= MAX_TTL
                or not operation.issued <= int(time.time()) < operation.expires):
            raise CoreRejected("administrative_proposal_invalid")
        try:
            self.admin_key.verify(signature, operation.message())
        except (InvalidSignature, TypeError, ValueError):
            raise CoreRejected("administrative_authorization_invalid") from None
        if operation.action == "register":
            data, scopes = self.verifier.decode(credential)
            if (data["client_id"] != operation.client
                    or not 0 <= int(time.time()) - data["iat"] <= 300
                    or SCOPE not in scopes
                    or identity_hash(self.verifier.identity(credential)) != operation.identity):
                raise CoreRejected("owner_proof_mismatch")

    def apply(self, operation, signature, *, credential=None):
        """Apply one separately authorized operation; no ambient authority.

        The trusted adapter owns the connection, migration and authentication.
        An existing transaction is rejected, not committed implicitly.
        """
        self._authorize(operation, signature, credential)
        fingerprint = hashlib.sha256(operation.message()).hexdigest()
        if self.db.in_transaction:
            raise CoreRejected("administrative_transaction_conflict")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._authorize(operation, signature, credential)
            prior = self.db.execute(
                """SELECT operation_hash,binding_id,binding_version
                   FROM owner_binding_admin_receipts WHERE request_id=?""",
                (operation.request_id,)).fetchone()
            row = self.db.execute(
                """SELECT id,owner_id,channel,scopes,active,version
                   FROM owner_adapter_bindings WHERE identity_hash=?""",
                (operation.identity,)).fetchone()
            if prior:
                if (prior[0] != fingerprint or not row
                        or prior[1] != row[0] or prior[2] != row[5]
                        or row[1] != self.owner_id or row[2] != "chatgpt"
                        or row[3] != json.dumps([SCOPE])
                        or row[4] != int(operation.action == "register")):
                    raise CoreRejected("administrative_receipt_conflict")
                return {"binding_id": prior[1], "version": prior[2],
                        "action": operation.action, "replayed": True}
            if operation.action == "register":
                if operation.expected_version != 0 or row:
                    raise CoreRejected("administrative_binding_conflict")
                if self.db.execute(
                        """SELECT 1 FROM owner_adapter_bindings
                           WHERE channel='chatgpt' AND active=1""").fetchone():
                    raise CoreRejected("administrative_binding_conflict")
                cursor = self.db.execute(
                    """INSERT INTO owner_adapter_bindings
                       (identity_hash,channel,owner_id,scopes,active,version)
                       VALUES(?,'chatgpt',?,?,1,1)""",
                    (operation.identity, self.owner_id, json.dumps([SCOPE])))
                binding_id, version = cursor.lastrowid, 1
            else:
                if (not row or row[1] != self.owner_id or row[2] != "chatgpt"
                        or row[3] != json.dumps([SCOPE]) or row[4] != 1
                        or row[5] != operation.expected_version):
                    raise CoreRejected("administrative_binding_conflict")
                binding_id, version = row[0], row[5]+1
                self.db.execute(
                    "UPDATE owner_adapter_bindings SET active=0,version=? WHERE id=?",
                    (version, binding_id))
            self.db.execute(
                """INSERT INTO owner_binding_admin_receipts
                   (request_id,operation_hash,binding_id,binding_version,action,created)
                   VALUES(?,?,?,?,?,?)""",
                (operation.request_id, fingerprint, binding_id, version,
                 operation.action, int(time.time())))
            return {"binding_id": binding_id, "version": version,
                    "action": operation.action, "replayed": False}
