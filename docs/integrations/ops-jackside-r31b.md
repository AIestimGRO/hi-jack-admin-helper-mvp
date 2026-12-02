# R3.1B — JACKSIDE consumer (OPS AI)

Base: R2.2 pilot commit 054fadd5fd0a0f27f2ff3950375a3422b957c88a.
No changes to JACKSIDE, iiko, staff logic or business data.

Transport: existing pinned SSH tunnel, fixed localhost:18090, no proxy,
no redirects. Token is only needed by the independent sync process.
Run `python -m ops_agent.jackside --sync` with /etc/hjops-jackside.env
as a root-protected systemd EnvironmentFile, HJOPS_JACKSIDE_CACHE pointing
to a private cache accessible by the same OS user as the bot.
Recommended timer: every 5 minutes, service timeout 180s. Do not start a
second Telegram polling instance. Sync failures do not block the bot.

Sync reads catalog and card snapshots and appends events/ledger by independent
cursors. Atomic SQLite transaction; incomplete responses preserve the last
successful cache. Private file (0600), no raw secrets in the cache from API.
Single production source per cache; never reuse for staging. Source restore/reset
detection is not yet automated: stop timer and investigate/rebuild cache if
JACKSIDE is restored or IDs reset. Retain prior cache securely for reconciliation.
Backdated events are fetched by ID, not event time. Cross-endpoint data is not
a global source snapshot; do not infer discrepancies from transient states.

Bot environment (no token required):
HJOPS_JACKSIDE_ENABLED=true
HJOPS_JACKSIDE_CACHE=/var/lib/hi-jack-ops-jackside/cache.sqlite3
HJOPS_JACKSIDE_DAILY_ENABLED=false

Private owner commands:
/jackside (today's Moscow-day totals; manual and timeout redemptions)
/jackside_purchases (today's purchased cards)
/jackside_redeemed (today's redemption events)
/jackside_pending (persisted active cards, not proof of unfulfilled delivery)
/jackside_catalog (active catalog, first 20)
/jackside_player NICK or ID (exact case-insensitive nickname or ID, first 20)
Explicit Russian phrase aliases for purchases and redemptions are supported.
No LLM input of customer records. No group reporting, automatic staff tasks,
or iiko matching. Daily owner report is separately opt-in, after 13:00 Moscow;
it reports today so far, not a closed accounting day. Stale cache is flagged
after 15 minutes. Quiz writes are not implemented. Future R3.2 will use
separate scopes and a draft lifecycle per JACKSIDE integration contract.

Tests: tests/test_ops_jackside.py, followed by existing OPS regression.
On deployment validate exact base/revision, back up agent state, sync twice
and compare counts, then enable bot reads and restart existing bot only.
Rollback: disable timer and feature, restore prior code/environment and
restart bot; no changes to source JACKSIDE.
