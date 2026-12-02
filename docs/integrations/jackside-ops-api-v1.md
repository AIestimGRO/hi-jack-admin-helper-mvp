# JACKSIDE → HI, JACK OPS AI — Integration API v1 (R3.1A)

## Deployment and service identity

Disabled by default. Configure only in JACKSIDE's protected runtime environment:

    HJC_OPS_API_ENABLED=true
    HJC_OPS_API_TOKEN=<random token, at least 32 characters>
    HJC_OPS_API_HOSTS=quiz-v2.hijackpoker.ru
    HJC_OPS_API_SCOPES=vault.catalog.read,vault.cards.read,vault.events.read

Use the verified staging admin host first; production must use its own token and
host configuration. Generate a cryptographically random token on the server
(e.g. openssl rand -hex 32); never commit, log or paste it into chat.
Use HTTPS via the configured private/admin endpoint or an explicitly configured
loopback connection. Do not expose this namespace via the public member host.
Enforce the host/path restriction at Nginx as defense in depth; the application
also checks the host. A host header is not a substitute for the service token.
Restart with a new token to rotate; set ENABLED=false to revoke. Do not reuse
staff sessions, cookies, master PIN or member credentials.

All paths start with /api/integrations/v1. Send Authorization: Bearer <token>.
No mutation methods, no public API docs, no use of ordinary request middleware.
The service dispatch bypasses legacy middleware that may run quiz cleanup and
analytics writes during GET. SQLite opens with mode=ro and query_only=ON.
Errors: 404 disabled/host mismatch/unknown endpoint, 401 bad credentials,
403 missing scope, 422 invalid parameters, 503 source database unavailable.
Success and error responses are non-cacheable; no credentials in payloads.

## Contract

GET /health: authorized read-only DB probe.
GET /capabilities: schema_version, granted scopes, reserved quiz scopes,
quiz_write_enabled=false.

GET /vault/catalog (vault.catalog.read): id, code (catalog identifier, not
a card secret), title, category, price_jc, validity_days, inventory_total
(null = unlimited), inventory_used (non-cancelled), is_active, updated_at.
Availability should be evaluated from active flag and inventory, not inferred
from price or card status. Re-scan catalog to discover updates.

GET /vault/cards (vault.cards.read): id, client_id, nickname, catalog_reward_id,
reward_title (current catalog title), source_type, price_paid_jc, status,
created_at, valid_from, valid_until, activated_at, activation_expires_at,
redeemed_at, redeemed_by_admin_id, redemption_event, cancelled_at,
cancelled_by_admin_id. source_type: purchase, final_prize, admin.
status: active, redeemed, expired, cancelled. Optional filters card_id,
status, source_type, since/until (created_at). Status is the persisted
source status, not recalculated by this endpoint.

GET /vault/events (vault.events.read): id, card_id (nullable if deleted),
catalog_reward_id, client_id, action, actor_id (admin ID if available),
actor_type, created_at. Event actions are passed through as stored, including
purchase_issued, final_prize_issued, issued, activated, redeemed,
activation_timeout_redeemed, activation_expired (legacy), cancelled, expired.
Actor type is conservative; system_or_unknown must not be attributed to staff.

GET /vault/ledger (vault.events.read): id, client_id, amount (signed JC),
operation_type (vault_purchase or vault_refund), card_id (source_id string),
actor_id, created_at. Other ledger sources are intentionally excluded.
No raw event details, card/QR/activation codes, PIN, phone, email or comments.

List responses:
    {"schema_version":1,"items":[...],"has_more":true,"next_cursor":123}

All lists: after_id (exclusive, default 0), limit (1–500, default 100).
Events and ledger also accept since (inclusive) and until (exclusive),
ISO 8601 with timezone offset. Returned timestamps are UTC ISO 8601;
legacy naive SQLite timestamps are interpreted as UTC per source convention.
Empty page has next_cursor=null; retain last successful checkpoint.
Use separate durable cursors for events and ledger, deduplicate on source
instance + entity ID. Initial import starts at zero; never mix staging
and production IDs. Advance checkpoints only after local transaction commits.
For mutable card/catalog rows, re-read full snapshots periodically and fetch
card_id when a new event arrives; ID-only pagination is not an update feed.
Do not filter ongoing event synchronization by timestamp (backdated timeout
events may arrive after the previous run). Pages are not a cross-request
database snapshot. Detect missing/reinitialized source separately.

## Operations and iiko

A purchase is not a physical delivery. Manual redemption (redeemed) and
automatic redemption (activation_timeout_redeemed) must be distinguished.
Current irreversible activation policy consumes a card after 15 minutes.
Neither a system timeout nor a missing iiko match proves misconduct.
JACKSIDE API does not itself run expiry/activation processing; it reports
persisted source state. If expiry processing is delayed, report pending
verification, not a confirmed physical delivery.
Prize/admin cards are separate from purchased cards. Use ledger to account
for actual spending/refunds. A card's stored price and current catalog price
are different concepts. Do not assume one reward equals one iiko line; create
an approved mapping by catalog_reward_id and iiko SKU, including quantities,
zero-price/discount handling, non-iiko rewards and ambiguous matches.
R3.1B/C implement the OPS consumer, mapping and reconciliation separately.

## Future Quiz API — required extension contract

Reserved scopes (not granted or implemented in R3.1A):
quiz.history.read, quiz.questions.read, quiz.draft.create, quiz.draft.edit,
quiz.schedule, quiz.publish. Capabilities never grants reserved scopes even if
configured. No write handler exists today.

Future separate quiz module must support BOTH classic quiz campaigns and
multi-issue daily_414 releases. Inspect/reuse the existing campaign, question,
option and issue services (staff_quiz_admin, jackside_multi_issue,
jackside_multi_runtime, quiz builder/services). Do not use direct ad-hoc
SQL writes or impersonate a master session. Current staff campaign create
does not by itself guarantee an unpublished draft: implement a real isolated
draft lifecycle before exposing it to an agent.

Proposed future contract (not live):
- GET /quiz/history and /quiz/questions: authorized private history and
  duplicate detection; never send answer keys to public member routes.
- POST /quiz/drafts: create a private draft (classic or daily_414), with
  idempotency key and explicit draft ownership.
- PATCH /quiz/drafts/{id}: edit own unpublished draft with expected revision.
- POST /quiz/drafts/{id}/schedule: validate timezone, overlapping issue,
  allowed schedule and configured prize/economy policy.
- POST /quiz/drafts/{id}/publish: separate permission; approval bound to
  draft revision and schedule unless owner explicitly enables autopublish.
  Default disabled; no changes to running or finished issues.

Validate question structure, correct answers, duplicate text, time budgets,
4:14 phase constraints, issue collisions and prize availability. Use approved
economy presets and quotas rather than granting unrestricted balances/prizes.
Log service identity, request/idempotency key, draft revision, approval and
publication outcome; never log auth token. Support dry-run, safe retries,
revocation and emergency publication disable. Separate service auth from
staff UI role and use shared domain validation. No balance/card mutation
scope is planned.

## Verification and rollback

Run tests/test_ops_integration_api.py and full project suite before staging.
Check real DB schema, reverse proxy routing, allowed host, unauthorized and
insufficient scopes, repeat pages, source timestamps, manual/timeout
redemption and refunds; verify normal staff/member traffic remains intact.
API disabled is the default even after deployment. Rollback by disabling
the integration and restarting or redeploying the previous verified commit;
no schema migration or data migration is introduced by this module.
