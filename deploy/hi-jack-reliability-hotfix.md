# Reliability hotfix — delivery isolation

Based on the 2026-12-02 incident: a deleted reply target caused HTTP 400 and blocked the entire outbox.

- Persist delivery classification, attempt count, retry time and terminal state in SQLite.
- Keep failed payloads in the original outbox; do not mark them delivered or resend them to another chat.
- Honor rate-limit cooldown across restarts. Retry transient failures at most five times.
- Treat unchanged edits as success; isolate expired callback acknowledgements.
- No changes to iiko, JACKSIDE, access control, or media processing architecture.
- Diagnostic SQL: SELECT outgoing_id, attempts, category, http_code, terminal, updated_at FROM delivery_failures ORDER BY updated_at DESC;
- Known limits: no automatic replay of terminal items, no automatic card recreation, no independent media worker, no full health command. Ambiguous network failures can cause duplicate delivery. Existing pending_outgoing views may include terminal entries.
- Acceptance: regression suite, then verify owner /onshift after a deleted source message in an authorized test chat.
