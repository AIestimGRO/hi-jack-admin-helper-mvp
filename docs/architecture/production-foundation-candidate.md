# JACK 5.0 — production foundation candidate

Deployment status: development branches only. Do not equate green CI with production certification. Verify the actual VPS SHAs and parallel changes before integrating.

## Implemented
- Rating review reminders at 20-minute intervals from confirmed Telegram Excel delivery, deduplicated per job/revision; old reminders suppressed after approval/rejection/revision. Small polling delay acceptable; no 60-minute escalation imposed.
- Owner copy without final approval buttons while Artem reviews. /jc_excel ID reissues the exact current immutable Excel and current-state buttons in private DM; does not recalculate or reset approval. Timer uses first successful delivery, including a resend.
- Rating worker for prepare, publish and recheck, independent of Telegram polling. Durable SQLite queue, one process lock, publish priority, one active work item per rating job, separate computation and final commit, persisted publication checkpoints, interrupted calculations issue a fresh table card, interrupted publications require explicit retry/verification. Never automatically repeat an uncertain write. Recheck failures have a dedicated blocked state. Existing commands not moved to workers remain synchronous.
- OWNER CONTROL: owner-only authenticated text entry, allowlisted group targets, durable independent worker, read/draft versus explicit send, exact reply anchor, recent contextual follow-ups, uniquely matched forwarded user text, stale source check, output limits, delivery reconciliation. Explicit comments replies only with separate opt-in; channel posting remains off. Ambiguous Telegram delivery is not exactly-once. Forwarded or edited/deleted messages may not be resolvable; never invent their source. General semantic search and free-form intent routing are not complete.
- R4.9 Mini App separate branch: nullable rating month, admin edit, Moscow default, monthly ranking uses override or actual date; legacy date-range API unchanged; explicit rating_month basis exposed and agent /jc_rating_month verifies server basis. No historical start dates rewritten.
- /health and local read-only health CLI show queue counts, errors, poller phase and component heartbeat ages. Optional systemd watchdog notifications emitted by poller and workers. A supervisor must be configured; no watchdog service is installed by this branch.

## Staging activation
Use isolated copy of the active DB/archive and a test bot/group. Verify installed Python/requirements, owner/chat IDs, settings, actual base commits and backup restore. Worker and poller must share DB/archive. Start exactly one process for each module under supervisor; keep Telegram credentials in poller only.
- HJOPS_RATING_WORKER_ENABLED=true on poller and rating worker. Rating worker needs existing authorized Mini App read/preview/apply credentials, same archive directory, and role settings. Command: python -m ops_agent.jackclub.rating_worker
- HJOPS_OWNER_CONTROL_ENABLED=true and HJOPS_OWNER_CONTROL_CHAT_IDS=<explicit comma-separated allowed IDs> on poller and owner worker. HJOPS_AI_ENABLED=true and dialogue/model settings; only owner worker needs AI key and no Telegram/integration write credentials. Command: python -m ops_agent.owner_control
- HJOPS_OWNER_CONTROL_COMMENTS_ENABLED=true only for explicitly approved comments chat; default off. No autonomous public posting.
- For systemd use Type=notify, NotifyAccess=main, Restart=on-failure, appropriate watchdog deadline based on measured operation duration; workers and poller emit READY/WATCHDOG. Initial suggested watchdog for poller/rating 15 min, owner worker 2 min; validate staging before enabling. Do not restart a potentially ambiguous write without checking its persisted checkpoint.
- Local read-only diagnostics: python -m ops_agent.foundation_health --db <path> --max-poller-age 900
- Do not disable rating worker with active pending/running jobs; drain or explicitly reconcile first. Owner-control flag can be disabled to prevent further sends; stop worker and inspect queued jobs. Disable comments independently.

## Release tests
CI must cover reminders and resend authorization, duplicate worker requests, interrupted prepare and uncertain import, forwarding and ambiguous target, context followup, permissions and stale reply, rating month/Moscow boundary, unchanged cumulative totals. Staging must test actual Telegram delivery, real buttons, competing commands during a long calculation, crash after publication request and receipt, backup recovery, restart watchdog, and partner contract compatibility. Pin final tested commit SHA.

## Remaining architecture work
Full module-by-module audit and risk registry; independent scheduling and processing of other long iiko/JACKSIDE/AI calls; uniform event bus, circuit breakers, full cross-service deadline/backpressure/priority/DLQ design; retention and seven memory classes, context/evals, budget accounting, business analytics, independent external alerts and full Control Center; load/soak/chaos/adversarial and DR tests. These are not claimed complete.
