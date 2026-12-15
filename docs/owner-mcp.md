# Owner MCP — DEV only

Thin official SDK adapter to the existing owner mission service. No AI process,
duplicate business database, unauthenticated route or new business tool.
Default is disabled; when explicitly enabled, read-only unless writes are
separately enabled. The adapter listens on loopback behind a reviewed HTTPS
proxy. No auto-provisioning. Only signed access tokens from a separately
configured OAuth authorization server are accepted. Use RFC 9068 access
tokens with exact audience, allowed client ID, maximum one-hour lifetime,
RS256 key >=2048 bits and explicit scopes. Public key rotation is an operator
procedure; no production issuer or client has been selected here.

Deploy gate: review dependency compatibility and audit, establish real
authorization server with discovery, PKCE S256 and supported client registration,
provision exact owner binding after proof of identity, test revocation,
scope intersection and exact approval, check HTTPS host/Origin and proxy.
Read-only acceptance first; enable writes only after actual end-to-end checks.
No direct external business writes are exposed, only existing mission flow.
Scoped read-only tools call the existing DomainTools allowlist directly (no second AI call):
club:read, supply:read, tasks:read, finance:read and knowledge:read.
Stock access excludes financial reports; no unrestricted chat/attachment/identity reads.

Required configuration (names only): HJOPS_OWNER_MCP_ENABLED,
HJOPS_OWNER_MCP_ISSUER, HJOPS_OWNER_MCP_RESOURCE,
HJOPS_OWNER_MCP_PUBLIC_KEY_FILE, HJOPS_OWNER_MCP_CLIENTS,
HJOPS_OWNER_MCP_PORT. HJOPS_OWNER_MCP_WRITES defaults to false.
Keep issuer, keys, bindings, client configuration and operational data private.

For real acceptance use the same canonical mission from ChatGPT and Telegram,
verify the worker output and audit, retry with same request ID, reject stale
prompt and unauthorized identity, and verify operation if either adapter
is unavailable. A green CI or HTTP fixture is not production acceptance.

## Narrow release candidate

Backport from PR #112 to the last verified production SHA 5f27b961f1e7d1c118aaa7c43a2ecdd43238f6a4. Existing Telegram notification behavior is preserved. No unrelated integration changes, model/budget changes, supply draft feature, rating correction or production deployment. Existing root deploy gate accepts only integration branch HEAD; this candidate is not deployable via that gate until a separately reviewed local administrator procedure is installed. No bypass or temporary branch switch.

## Tunnel transport contract

The OAuth audience must match the exact verified connector-facing HTTPS MCP resource (including the tunnel path when applicable), while the MCP HTTP listener stays on 127.0.0.1. The local PRMD aliases are mapped to the configured resource's metadata. Do not infer the audience from Host/forwarded headers. The public browser authorization endpoint remains the responsibility of the real OAuth issuer. End-to-end OAuth discovery and exact audience must still be verified through the live tunnel before accepting production.

Authelia v4.39.28 live synthetic authorization-code flow confirmed a signed RS256 at+jwt with exact audience, issuer, client and a `scp` string array instead of `scope`. The verifier now supports either representation with strict shape validation and rejects conflicting dual claims. This is format compatibility, not a permission expansion. No production authorization or identity binding is implied.


## Optional independent enrollment service — draft review contract

The existing entry point and 13 read tools are unchanged by default. The
optional owner_enrollment_runtime entry point adds a proposal-only MCP tool
and an independent administrator API on a filesystem-restricted Unix socket.
A proposal uses the actual verified OAuth bearer, exact issuer/resource/client,
and the fixed initial mission:read scope. It expires in at most 120 seconds;
the bearer stays only in bounded process memory and is purged. A proposal
does not create a binding. The administrative client validates the canonical
preview and requires independently verified identity and operation fingerprints;
only a signature from a separately trusted Ed25519 administrator can authorize
a registration or revocation. The service never holds that signing key. An
atomic receipt supports reconciliation after restart. Revoked identities cannot
silently reenroll. There is no business write enablement.

The new runtime requires explicit opt-in, a non-root service account, one
reviewed OAuth client, a root-controlled public trust key and a service-owned
0700 directory containing a 0600 Unix socket. The public MCP listener never
mounts administrative routes; the admin listener never serves MCP. Startup
only performs the additive receipt-table migration on an existing OPS database.
The administrative client relays an independently produced signature and does
not generate keys or mint authorization. No production trust configuration,
key custody changes, live identity mapping, systemd switch, controller pin
change or deployment is included in this draft.

Release gate: establish the independent administrative authority and exact
identity-proof review, approve the private service configuration and deployment
controller through the existing local administrator procedure, preserve current
root access, OAuth/tunnel and rollback, verify current live SHA and active
operations, and independently accept the restricted registration contract.
Do not use a privileged runner or the local root account to evade a previously
refused grant. A normal code installation is separate from permission changes.
The existing entry point remains available for rollback; no business data
restore is implied.
