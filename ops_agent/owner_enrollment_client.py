"""Administrative client for the isolated owner enrollment service.

Relays only an independently produced signature over a reviewed operation.
No private key generation, signing authority, bearer token, or live defaults.
"""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import stat
import sys

import httpx

from .owner_enrollment import BindingOperation
from .owner_enrollment_broker import REQUEST_PATTERN

FINGERPRINT = re.compile(r"[a-f0-9]{64}")


def checked_preview(value, request_id):
    if not isinstance(value, dict) or set(value) != {"operation", "fingerprint", "signature_message"}:
        raise ValueError("invalid administrative preview")
    op = BindingOperation(**value["operation"])
    raw = base64.b64decode(value["signature_message"], validate=True)
    fingerprint = hashlib.sha256(op.message()).hexdigest()
    if (op.request_id != request_id or raw != op.message() or value["fingerprint"] != fingerprint):
        raise ValueError("administrative preview mismatch")
    return op


def transport(path):
    path = Path(path)
    if not path.is_absolute() or path.parent.resolve() != path.parent:
        raise ValueError("absolute private socket path required")
    directory, endpoint = path.parent.lstat(), path.lstat()
    if (not stat.S_ISDIR(directory.st_mode) or stat.S_IMODE(directory.st_mode) != 0o700
            or not stat.S_ISSOCK(endpoint.st_mode) or stat.S_IMODE(endpoint.st_mode) != 0o600
            or directory.st_uid != endpoint.st_uid):
        raise ValueError("unsafe administrative socket")
    return httpx.HTTPTransport(uds=str(path), retries=0)


class AdminClient:
    def __init__(self, client):
        self.client = client

    def _post(self, action, payload):
        response = self.client.post("/v1/enrollment/" + action, json=payload)
        if response.status_code != 200:
            raise ValueError("administrative request refused; reconcile receipt before retry")
        return response.json()

    def preview(self, request_id):
        if not REQUEST_PATTERN.fullmatch(request_id):
            raise ValueError("invalid request ID")
        value = self._post("preview", {"request_id": request_id})
        checked_preview(value, request_id)
        return value

    def submit(self, request_id, expected_fingerprint, expected_identity, signature):
        if (not FINGERPRINT.fullmatch(expected_fingerprint)
                or not FINGERPRINT.fullmatch(expected_identity)):
            raise ValueError("independently verified fingerprints required")
        p = self.preview(request_id)
        op = checked_preview(p, request_id)
        if p["fingerprint"] != expected_fingerprint or op.identity != expected_identity:
            raise ValueError("administrative review mismatch")
        if len(signature) != 64:
            raise ValueError("independent Ed25519 signature required")
        return self._post("approve", {"request_id": request_id,
                           "signature": base64.b64encode(signature).decode("ascii")})

    def receipt(self, request_id):
        if not REQUEST_PATTERN.fullmatch(request_id):
            raise ValueError("invalid request ID")
        return self._post("receipt", {"request_id": request_id})

    def revoke_preview(self, binding_id):
        return self._post("revoke-preview", {"binding_id": binding_id})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", required=True, help="reviewed private administrator socket")
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("preview", "receipt"):
        sub.add_parser(action).add_argument("request_id")
    sub.add_parser("revoke-preview").add_argument("binding_id", type=int)
    submit = sub.add_parser("submit", help="relay an independent operation-specific signature from stdin")
    submit.add_argument("request_id")
    submit.add_argument("--expected-fingerprint", required=True)
    submit.add_argument("--expected-identity", required=True)
    args = parser.parse_args()
    try:
        with httpx.Client(transport=transport(args.socket), base_url="http://localhost",
                          timeout=5.0, trust_env=False) as http:
            client = AdminClient(http)
            if args.action == "preview":
                result = client.preview(args.request_id)
            elif args.action == "receipt":
                result = client.receipt(args.request_id)
            elif args.action == "revoke-preview":
                result = client.revoke_preview(args.binding_id)
            else:
                value = sys.stdin.buffer.read(128).strip()
                signature = base64.b64decode(value, validate=True)
                result = client.submit(args.request_id, args.expected_fingerprint,
                                       args.expected_identity, signature)
            print(json.dumps(result, ensure_ascii=False))
    except (ValueError, TypeError, KeyError, OSError, httpx.HTTPError):
        print("ADMIN_REQUEST_FAILED: verify the independent review and reconcile receipt", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
