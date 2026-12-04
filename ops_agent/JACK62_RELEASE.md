# JACK 6.2 — deterministic first + production tournament creation

Candidate based on accepted JACK 6.1.1 deployed SHA 3e8754d464afb8c3ec5ba19c63aa89385b5d2fff.
Runtime and production activation are separate evidence. No live deployment is asserted by these commits.

## Deterministic-first policy

Authenticated private owner requests enter conservative, versioned workflow registry before the ordinary model planner. Unmatched requests retain the existing model/approval/budget controls. A recognized workflow is persisted in SQLite with a definition digest and reuses the same typed tools, approval cards, operation journals and receipt checks. No model calls for recognized standard missions, including their final reports; failed/uncertain operations are not automatically handed to a model for retry. Explicit native commands remain independent. Approved task closure with exact ID/outcome/reason uses current task snapshot and approval. Existing rating calculation/recheck commands have exact natural aliases and use native workflow (not an automatic rating import). Standard task list, shift, health, iiko stock/prices/finance/daily report, local rating jobs and explicit publication/details queries are implemented. Use /workflow_stats for deterministic mission count, states and recorded model calls plus native-route count. Native route count is not a success or billing receipt.

## Schedule

Owner private text examples:
- Джек, создай турнир HONOR & MORE на 23 декабря
- Создай на 2026-12-23 турнир HONOR & MORE в 19:10
- Подготовь турнир HONOR & MORE на 23 декабря (preview only)

Dates resolved in Moscow; missing year means nearest occurrence not in past; preview limited to existing future horizon. Exact normalized title/alias, newest preceding template, duplicate checks, same icon storage reference, features/rules, buy-in/currency/registerability, location/capacity/waitlist. No registrations, results or historical rating copied. Start defaults weekday 19:10, weekend 19:00. Explicit approval binds to server-generated preview hash. Changed source, duplicate, stale approval or missing dispatcher stops. Publish checkpoint then status readback; never blind replay. Verify exact parameters and both dispatch receipts (start broker and event partner). Broker receipt is not evidence that the game later started. The release preserves native lifecycle (start and existing +2min transition) and Nenadengi event sync, not new rating partner write rights.

The new no-model publishing path covers one clearly specified tournament per private owner request. Multi-line/photo/ambiguous requests, legacy EXPRESS group approval and legacy stage schedule are not silently upgraded to production publishing. Owner may use existing AI planner for complex requests, which has the same narrow production tool permission and approval. No generic write or purchase permission is enabled.

## Activation

Mini App R5.0 backend target 0c859d865ef9b90af752417ec41736a708b1934d (private repo feature/jackclub-production-schedule-r50). Installer deploy/r50-schedule.sh verifies exact existing R4.9 mount, runs isolated full PostgreSQL regression and restores backup to isolated DB for migration rehearsal, updates backend only, sets distinct schedule credential and starts committed dispatcher timer. It does not create a tournament. Existing frontend/celery/Redis/production rating scopes remain unchanged; code rollback leaves additive migration/data intact. Actual VPS state must match preflight. Existing event partner configuration is required, not verified by a secret dump.

OPS installer deploy/jack62-activate.sh verifies actual Mini App preview using new credential with no publish, then runs full OPS/JACKCLUB regression as hjops in a separate worktree, backs up local data/config, activates deterministic and dedicated schedule flags and checks four fresh heartbeats. Keep HJOPS_AGENT_WRITE_ENABLED false and staging writes disabled. Shared policy flags HJOPS_AGENT_DETERMINISTIC_ENABLED, HJOPS_AGENT_SCHEDULE_WRITE_ENABLED, HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED true; token only in mission worker's individual env. Existing local write, routing, review and API cap retained. Developer/updater timers remain paused. Do not send token in chat or commit it. The installer uses a private interactive token prompt.

## Acceptance

Full VPS regressions must pass before switching each environment. After both installations, owner explicitly requests a real intended tournament and confirms exact card. Confirm actual schedule ID/readback, source icon match, start/partner receipts, one publish only and zero agent_calls for a deterministic mission. Check /workflow_stats, task list, shift, and fallback complex goal. No fictitious live test tournament. Operator must provide output; we have no direct VPS access.
