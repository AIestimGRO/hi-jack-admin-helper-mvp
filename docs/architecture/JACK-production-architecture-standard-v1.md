# JACK — Production Architecture & Engineering Standard v1.0

Status: target standard accepted for development; not a certification of the running system.
Scope: Hi, Jack OPS AI, Mini App/JACKSIDE, Telegram, iiko and subsequent integrations.
Baseline for this candidate: OPS AI 685832a2e65abfb82a816d394c24b09ab1f57e85; Mini App b420f96852dce37d1c61d875a2f2dbcb570e6611. Verify actual deployed SHAs and parallel branches before activation.

## Architecture and invariants
Modular monolith with isolated, bounded worker processes, durable state and explicit adapters. Preserve functioning modules; do not introduce Kubernetes or a multi-agent fleet without measured need. JACK is one persona; target autonomy L4 per permitted process, never blanket L4. Strategic, personnel, financial and permission changes remain under human control.

Each change answers: normal flow, failure flow, isolation, recovery, evidence from tests. No release on compile success alone. No model-generated permission, recipient or financial decision is trusted without deterministic policy. No rating publication without existing versioned human approvals and idempotent write verification.

## Required capabilities and evidence
| Area | Target mechanisms | Evidence required |
|---|---|---|
| Reliability | Event bus, durable priority queue, dead-letter queue, retry/backoff, circuit breaker, idempotency, checkpoint, watchdog, backpressure, graceful shutdown, degraded operation | Crash before/after dispatch; timeouts; duplicate events; bounded queue; restart; unrelated commands still work |
| Decision architecture | Intent router, planner, policy engine, executor, verifier, state machine, human approval, uncertainty handling, execution budgets | Ambiguous request cannot send/write; policy blocks unapproved targets; verify outcome independently |
| Memory | Working, episodic, semantic, procedural, decision, personal, experience; version, source, timestamp, confidence, corrections, scope | Conflicting facts cannot replace approved rules; privacy boundaries; scoped retrieval |
| Security | RBAC/ABAC, least privilege, tool permissions, injection and memory poisoning defenses, secret management, audit, kill switch, approval gateway, sandbox, data-loss prevention | Adversarial input and forged actor tests; no secrets/financial or customer data in group output; revoke permissions before dispatch |
| Intelligence | Specialized competencies on one core; deterministic calculations; bounded model planning | Replay model outputs and contract checks; no duplicate agent personalities |
| Proactivity | Event/anomaly detection, predictive stock, dependencies, deadlines, escalation, goals, decisions, root cause, opportunities, feedback | No premature accusations on stale data; deduplicated reminders; human-reviewed recommendations |
| Observability | Structured events, correlation IDs, queue age, health, delivery receipts, freshness, costs, incidents, independent monitor | Detect blocked poller and stale worker; report degraded integrations; no secret values in logs |
| Cost | Model routing, caching, bounded context, per-operation and daily/monthly budgets, token metrics | Limits enforced outside model; inexpensive deterministic path for timers and calculations |
| Learning | Observe, analyze, propose, approve, apply, evaluate; code changes only by controlled releases | Approved business rules versioned; malicious content cannot modify policy; revert a lesson |
| Data | Source of truth, reconciliation, lineage, freshness, validation, conflict resolution, transactional outbox, compensating actions, API versioning and contracts | Source timestamps, replay, reconciliation after ambiguous external write, no duplicated rating |
| Engineering | Unit, integration, contract, E2E, chaos, load, soak, security, LLM evals, adversarial, regression, disaster recovery; flags, staging, migrations, rollback | All applicable checks recorded; backup restored in isolation; production smoke test and monitoring |

## Initial code inspection (not exhaustive audit)
- ops_agent/core.py has a persistent processed_updates/cursor/outgoing store and role allowlists. Existing authorization must remain.
- ops_agent/bot.py calls agent.process and module ticks serially before deliver_pending. Blocking network/model work can delay all polling; need measured independent worker/dispatch architecture and nonblocking command acknowledgements.
- Existing delivery retry records and cooldown must be reused, not replaced with unbounded retries. Telegram timeout after a send is an ambiguous outcome; do not promise exactly-once delivery.
- jackclub/desk.py and workflow.py already have a durable job/review state and immutable artifact checks. Preserve preliminary/final approval separation, and add durable reminders and delivery status, safe resending and reconciliation on restart. Current multiple SQLite journals need crash-window tests.
- multichat.py retains scoped observations; dialogue.py deliberately scopes retrieval to a single chat. OWNER CONTROL needs a separate owner-only policy path, not relaxing employee chat context restrictions. Only data received by the bot can be searched; no claim of arbitrary Telegram history.
- memory_v2.py has identities, verified names, scoped history; multichat.py has knowledge proposals with approval. Reuse rather than duplicate. Full memory taxonomy coverage and retention are unverified.
- Existing iiko/JACKSIDE modules and regression tests exist; exact circuit breaker, freshness, cost, recovery and security coverage requires deeper audit.
- Mini App monthly leaderboard previously grouped by started_at. R4.9 adds nullable month override with Moscow default; cumulative history, partner schedule, registration contributions and rating writer stay independent.

## Work packages (one development program, separate activation gates)
A. R4.8.1 rating review: 20-minute timer from delivered Excel, stop at approval/rejection/revision, owner copy, resend without recheck, delivery receipt, failure diagnostics. No escalation interval imposed unless approved.
B. Core: durable inbox/outbox, worker leases, process isolation, prioritized cheap commands, bounded I/O, recovery, independent watchdog; separate long computation from polling. Build a migration/recovery strategy for current SQLite journals before moving work across processes.
C. OWNER CONTROL: authenticated owner private commands in natural language, allowlisted chat resolution, exact message and sender anchoring, scoped retrieval, drafts versus explicit send, follow-up tone, safe forwarded references, audit and verified delivery; no direct channel publication, no leaking private strategy into staff chat. Feature flag and adversarial tests.
D. R4.9: month override and admin control, schema migration without historical rewrite, test Moscow midnight/year boundaries and idempotent import. Restore previously adjusted start dates only after verifying the exact original values; no guessed data correction.
E. Governance, memory/learning, integrations, monitoring/control center, cost, proactive business analytics: close gaps based on the full audit, not by naming mechanisms only.

## Release gate
Pin actual deployed refs and reconcile parallel branches; snapshot data/configs; test on isolated copies, restore backup; run full CI and relevant chaos/load/soak/evals; document new env flags, migrations, kill switch and exact rollback. Enable independent features in controlled steps. No merge/deploy or production DB write from this candidate until verification. Record incident cause separately from hypotheses.
