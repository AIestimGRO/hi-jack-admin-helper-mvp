# JACK OWNER2 pairing implementation plan

**Goal** — One owner can authorize mission reads in the existing Telegram Mini App, compare the same mission in both clients and revoke access.
**Architecture** — The existing authenticated MCP read can return an expiring pairing challenge instead of unbound data. Only a fresh signed owner session in CONTROL can preview and confirm the exact operation. JACK CORE owns binding state and receipts in OPS SQLite.
**Stack** — Python 3.12, SQLite, existing MCP SDK and WSGI, Telegram WebApp, plain JS.
**Contract** — 15 Dec 2026 option B. No new services, secrets, business writes, remote enrollment or use of PR 116.

## Review focus

- An OAuth bearer alone never authorizes club data. An invalid bearer cannot initiate a challenge.
- The owner must use their own code. A second identity cannot displace the first.
- Stale Telegram sessions, changed previews, replay after revoke and concurrent decisions fail closed.
- The binding cannot authorize another OAuth resource, client, scope or owner.
- Rollback keeps live records and cannot reactivate a revoked grant or expose a new grant to old code.

## Work and evidence

- [x] In tests/test_owner_pairing.py use synthetic OAuth and Telegram credentials with a file-backed OPS database. Exercise denial, preview, confirm, canonical read, conflict, expiration, concurrent retry, audit failure and revoke. Run the tests on the base first.
- [x] Implement ops_agent/owner_pairing.py, wire ops_agent/owner_mcp.py and ops_agent/control_app.py. Keep owner_core.py authoritative. Use BEGIN IMMEDIATE for compare-and-set. Verify with pytest on the owner and CONTROL suites.
- [x] Add owner confirmation and revoke UI in ops_agent/control_web/app.js. Render mission id, revision and version. Check the browser using synthetic signed sessions. Keep preview/demo separate.
- [ ] Verify the exact pull request head with isolated MCP, OPS, backend and browser jobs. Stage a pinned installer in private control, check backup and rollback, then read the live service state and verify identical IDs/statuses/versions in both clients. Never treat a green build as a production receipt.
