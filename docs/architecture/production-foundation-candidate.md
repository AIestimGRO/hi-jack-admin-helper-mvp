# Production foundation candidate — R4.8.1 + OWNER CONTROL

Do not deploy this branch as a full production upgrade yet. The code at e6ce4990b7a56528716a8d171b8597054ffe9552 passed the combined regression (run 47106099772). This does not certify the full architecture standard or the live Telegram delivery path.

## Current implementation
- Review reminder: every 20 minutes from confirmed Excel delivery (Telegram message ID), tied to job/revision, no catch-up burst, blocked after review state changes. Poller scheduling can still delay delivery while existing rating I/O blocks; this is not yet a strict SLA.
- Owner copy on rating-writer path without approval buttons; ordinary preliminary read-only mode retains the existing review policy.
- OWNER CONTROL: durable SQLite jobs, independent model worker, short job-claim transaction, bounded model call, 90-second lease, 10-minute expiry, owner-only authenticated text entry, explicit internal chat allowlist, source fingerprint recheck, separate draft and send modes, receipt reconciliation. Feature off by default. Existing Telegram delivery is still shared; ambiguous Telegram delivery is not exactly-once.
- Supported first slice: named STAFF, ALL STAFF, EXPRESS, DEALER; recent replies to configured Artem/Ilya identities or explicitly last message; fresh context read/draft or explicit new message. Multiple matches require clarification. No arbitrary Telegram history, channel/comments publication, arbitrary forwarded-message resolution, or multi-turn target persistence yet.

## Staging activation only
Use a copy of the active database and a dedicated test bot/group. Verify current deployed SHA and all parallel changes first. Both worker and poller need the same staged HJOPS_DATABASE_PATH and owner/internal role settings.
Set HJOPS_OWNER_CONTROL_ENABLED=true and HJOPS_OWNER_CONTROL_CHAT_IDS to a comma-separated subset of approved internal chat IDs. Set HJOPS_AI_ENABLED=true and existing dialogue/model settings. Worker must have AI credential and DB access but no Telegram token, iiko/JACKSIDE write credentials, or deployment privileges. Poller remains the only Telegram sender.
Start exactly one worker under a dedicated supervisor, with the same tested Python environment:
    python -m ops_agent.owner_control
A production systemd unit is not installed by this branch. Before enabling, verify worker health marker, real Telegram receipt, no public disclosure, edited/deleted target handling, restart recovery, expiry and kill switch. To disable, set HJOPS_OWNER_CONTROL_ENABLED=false on poller and worker and stop worker; stale queued sends fail authorization.

## Outstanding release blockers
Full audit; independent long-running rating/other integration workers (current serial poller remains), safe resend and delivery failure alerts, global queue/priority/backpressure, watchdog, per-service circuit breakers, full security/LLM adversarial tests, load/soak/DR, memory and business-intelligence extensions. Do not equate this slice or green unit CI with completion of those mechanisms.
No production deployment or database migration was performed by this branch. R4.9 is in the separate Mini App branch feature/jackclub-rating-month-r49.
