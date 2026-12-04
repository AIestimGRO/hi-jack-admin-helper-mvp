# JACK 6.1 / 6.1.1 — Operational Intelligence (operator-accepted baseline)

Historical base commit: 98bf4d22d67cc183751ac9c6440cad3f07f51a65.
Verified intermediate commit: e1591206590f54e02b13617e66648a9398115c05
(570 OPS tests and 53 JACKCLUB tests reported by operator).

## Implemented
- Moscow clock in every plan; attendance before 14:00 is not overdue.
- Explicit /test commands do not enter live routing or memory. Existing
  explicit test tasks are excluded from mission task reads; no automatic deletion.
- Existing StaffDesk operational status, original task evidence, reported issue,
  recent history and timestamps are exposed to the mission planner.
- A narrowly recognized relative deadline is a candidate based on record creation,
  not a persisted or confirmed due date; unknown deadlines stay unknown.
- Task snapshot and approval-bound completion/cancellation; atomic resolution of
  2–5 related tasks with separate outcomes. Existing rejected status represents
  cancellation, with explicit owner_cancelled history, not a false completion.
- Existing knowledge store is read in each mission; bounded, redacted current
  rules with coverage metadata. Explicitly approved rules can be saved using
  the existing versioned memory store; no automatic permission or code changes.
- Live participant aggregate flags for a tournament, not proof of correct scores.
  A revision-zero tables job with no worker history and no write attempt can be
  superseded after explicit approval. It is not marked verified.
- Optional independent model review of read-only mission conclusions, within
  existing shared mission/day/month budgets. Reviewer can revise or block an
  unsupported answer; it is not an authoritative factual verifier.
- Optional automatic selection of configured reasoning/deep profiles; engineering
  stays manual. Plain-text final output and ledger cost estimate when enabled.

## Activation (explicit operator policy)
Defaults preserve the existing deployment and full-write switch.
The following opt-in environment variables are read by all JACK6 processes:

    HJOPS_AGENT_LOCAL_WRITE_ENABLED=true
    HJOPS_AGENT_AUTO_REASONING=true
    HJOPS_AGENT_REVIEW_ENABLED=true

Local write flag permits only task_resolve, task_resolve_group, knowledge_save,
rating_abandon_local, each still requiring the existing owner approval.
It does not enable full writes, production schedule or rating import, sending
arbitrary chat messages, or self-deployment. Keep those existing flags unchanged.
Changing policy invalidates pending mission configuration hashes.

## Acceptance and limitations
Run the existing full OPS and JACKCLUB suites in a separate worktree with no live
credentials before deployment. The operator reported full isolated and service-user regressions passing for both releases (see below). Do not mark legacy tasks complete or old rating verified
without separate evidence/owner resolution. Historical unmarked test messages
may still exist; no blanket historical migration is performed. Task closure
across a group of related tasks is explicitly approved, not fuzzy auto-matching.
A declared current status outside the task workflow is not automatically known;
the operator can resolve it via the new tools. Scoped policy was explicitly activated on 2026-12-04; unrestricted mission writes and schedule writes remain disabled. A second model invocation is
not a guarantee against semantic errors. The commits alone do not change VPS data or external systems; the deployment and operator-approved local operations below are separate evidence.


## Deployment and acceptance — 2026-12-04

Status: 6.1.1 accepted by operator as working baseline. This is not a claim that every optional feature has passed a live end-to-end test.

| Release | Exact deployed code | Operator VPS regression |
|---|---|---|
| 6.1 | `0ff55484bdcc6d91c88a7f952e3b8e904345ad1c` | 579 OPS + 53 JACKCLUB = 632 |
| 6.1.1 | `3e8754d464afb8c3ec5ba19c63aa89385b5d2fff` | 583 OPS + 53 JACKCLUB = 636 |

Both deploys reported a verified local data backup, all four service health checks fresh, and no pending outbox messages. The 6.1 activation used the shared policy environment across poller, owner, rating and agent worker; individual service configuration files were preserved. All three opt-in flags above were confirmed in the running process environments during activation. The hotfix preserved configuration. The daily API cap remained $1. Developer/updater timers were intentionally paused. Reconcile them separately; do not automatically resume against a new baseline.

Reviewed activation installer: `deploy/jack61-activate.sh` at commit `1faccebb782593bf3f16a6790bbe9a2a09e69b4f`. Earlier installer attempts incorrectly expected all workers to load the poller's individual environment file; preflight rejected those attempts. The corrected version uses the shared JACK6 policy file. For subsequent code-only updates use `deploy/jack6-hotfix.sh` with an exact reviewed descendant SHA, clean tracked tree, no active operations, isolated full regression, verified backup and fresh service heartbeats. A code rollback is not an automatic database restore.

### 6.1.1 dialogue hotfix

- A proposed write should become an exact approval card, not a finished answer asking for permission in prose. An unresolved decision can stay in wait_question; a narrow confirmation-request guard catches some erroneous finish responses.
- Text confirmation is bound to the delivered approval card and matching operation scope; ambiguous requests do not authorize a write. Closing-specific confirmations cannot authorize unrelated writes.
- Explicit replies and recent unambiguous continuations to a delivered final report carry bounded prior context into a new mission. Re-read state and obtain a new exact write approval; never inherit approval from the previous mission. Other subsystems' reply-bound approvals remain separate.
- Four regression cases cover lost confirmation context, terminal-report continuation, intervening notification and mismatched approval scope.
- Operator verified a real atomic task-group cancellation: both previously approved tasks changed to rejected, distinct owner_cancelled history/audit entries persisted, approval digest recorded, step done and mission verified. No external document edit was asserted. Legacy explicit test tasks were then manually cancelled with backup, audit and history; the operator reported zero open tasks at that point.

### Remaining limitations / independent gates

Natural-language dialogue is not a general persistent world-state or discourse engine. The confirmation guard and implicit continuation rules are deliberately bounded; explicit replies remain useful. Local knowledge persistence and rating publication/reconciliation tools are implemented and enabled under scoped policy, but separate live receipts for those paths are not established by the task-group acceptance. Read-only review is model-based and cannot guarantee truth. A local verified rating state is not independent proof of correct scores or partner delivery. Uncertain delivery must be reconciled, not blindly retried. External write scope, legacy rating policy, R5.0 schedule, provider reconciliation, full restore and developer/updater reactivation remain separate controls. Do not equate operator acceptance with unbounded autonomy.

This document records deployment evidence; a documentation-only commit is not the deployed runtime SHA and does not require redeployment.
