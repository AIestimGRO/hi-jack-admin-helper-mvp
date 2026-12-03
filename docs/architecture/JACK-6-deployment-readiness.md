# JACK 6.0 — follow-up audit and deployment candidate

The previous audit is retained as historical evidence. This supplement records changes made after it. Code is in feature/jack6-agent-runtime; Mini App R5.0 remains an independent, opt-in backend candidate at 4f8e70ffaac0d0e25d5aa46a50904dde4fbb64ab. No production service or database was changed by the implementation author.

## Closed at source/test level
- Owner-confirmed voice transcript enters the same durable mission runtime. Exact delivered transcript, real owner identity, TTL, and one-time use checked. Legacy media opt-in and 30-second/size limits preserved.
- Follow-up to an exact final mission card can start a fresh mission with bounded prior report context; approvals are not inherited.
- Composite read-only skills can be created after approval, versioned, discovered and reused. Definitions are typed fixed calls (up to 4), with checked parameter examples and exact inputs. No generated executable code, arbitrary SQL, recursive skills, additional privileges or writes.
- Development proposal goes through a SQLite gateway to the existing poller-owned spool. No Telegram/GitHub credentials in the mission worker; no direct access to developer spool. Developer baseline and protected root installer baseline aligned to JACK6. Large synthetic request IDs accepted. Existing CI, exact-head approval, file allowlist and emergency controls remain.
- The protected installer now records the original active runtime group before switching code, stops dependent workers and starts the same group, checks fresh health, and rolls code back if health fails. Tests replace systemd/GitHub with fixtures. Actual host coordination (including the separate developer timer and updater) remains an acceptance gate.
- The new mission write flag defaults OFF. HJOPS_AGENT_ENABLED and HJOPS_AGENT_WRITE_ENABLED must be explicitly configured. Legacy workflows are not disabled by the new mission-only write gate. Existing uncertain external operations still require reconciliation.
- Added read-only VPS inventory, optional configured-provider model catalog GET, and pinned code-only staging script. Staging runs the regression as hjops without live credentials, verifies local OPS SQLite backups, stops developer/updater timers, checks runtime heartbeats, and attempts code rollback without restoring old databases. This is a staged release, not activation. Do not execute it until the read-only inventory confirms the assumed layout, versions, permissions and idle services. External caches, PostgreSQL and external effects are not part of this script's backup.

## Remaining acceptance gates
- Models: exact supported model IDs and effort combinations, approved real rates and per-mission/daily/monthly limits. A model catalog GET alone proves neither Responses compatibility nor tariff. Verify all already-used legacy models and media reserves before enabling the shared budget, and separately provision the developer budget. No fabricated values.
- Production host: actual unit files, code ancestry, env, permissions, dependencies, restored backup of live data, live E2E and controlled failover. No direct host access was available.
- Developer: install the protected root-owned installer manually after verifying the release; reconcile old developer requests/PRs/epochs and actual branch on VPS. Stop old updater. First validate isolated proposal, CI, merge, group restart, rollback. Model cannot modify the protected runtime, security policy, writer, or installer. New arbitrary API/tool code is not automatically admitted by this bounded skill system; new integrations need reviewed implementation.
- Media/files: voice supported in new runtime. Existing office files and image handling remain bounded legacy paths; a fully unified multimodal context and file-driven mission execution are not claimed.
- Mini App: no frontend changes necessary. New schedule API needs separate migration/backup, credential, dispatcher and live checks. Current code's two-minute status transition may intentionally close registration; do not assume it describes duration of actual play. Existing business rule remains unchanged; do not activate schedule writes until its intended semantics are verified.
- Long-running quality, prompt-injection red-team, provider billing reconciliation, external cache restore and partner end-to-end remain separate operational tests. Prior P1/P2 items not explicitly closed above remain open.

## Read-only next step
On the JACK VPS, fetch the exact branch once; extract deploy/jack6-preflight.py from the verified commit into a private root directory and run with --list-models. The script prints model identifiers, flags, unit state, DB table counts, paths, free space and credential presence only. It never outputs credential values or performs inference. Review the output before code-only staging. No restarts, writes to live database or installation occur during preflight.

## Activation order
1. Validate candidate SHA/CI and current host. Verify backup/restore. Run deploy/jack6-stage-code.sh with the exact reviewed SHA from a private root-owned copy only after acceptance of preflight. Existing services restart; new mission flags remain disabled.
2. Install protected developer installer copy from the reviewed candidate after manual review. Preserve emergency stop and reconcile old installer ledgers. Keep developer timer off until branch/spool/permissions tested.
3. Configure exact profiles, prices and approved limits following JACK-6-rollout.md; synchronize shared ledger/rates with each enabled legacy model process. Generate separate worker env; do not include Telegram/GitHub tokens. Install hjops-agent-worker.service. First enable only HJOPS_AGENT_ENABLED=true with HJOPS_AGENT_WRITE_ENABLED=false, confirm worker health and real model use. Then enable typed writes after approval and controlled test. Do not enable schedule writes yet.
4. Mini App R5.0 is a separate backend deployment and acceptance gate; validate the migration and dispatcher on a restored copy before changing working Mini App R4.9. Only then authorize the scoped production schedule key.
5. Controlled developer release and rollback test; then resume the old developer service with its new baseline and isolated budget.

## Verdict
Code preparation and offline regression can be completed in GitHub. Live production approval remains conditional on actual host checks and verified provider/budget/partner configuration. Do not confuse a green CI result with deployment completion.
