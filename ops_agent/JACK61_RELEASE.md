# JACK 6.1 — Operational Intelligence (release candidate)

Base deployed commit: 98bf4d22d67cc183751ac9c6440cad3f07f51a65.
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
credentials before deployment. Tests for this candidate are authored, not yet
reported as passing. Do not mark legacy tasks complete or old rating verified
without separate evidence/owner resolution. Historical unmarked test messages
may still exist; no blanket historical migration is performed. Task closure
across a group of related tasks is explicitly approved, not fuzzy auto-matching.
A declared current status outside the task workflow is not automatically known;
the operator can resolve it via the new tools. New mission writes remain disabled
until the scoped policy is explicitly activated. A second model invocation is
not a guarantee against semantic errors. No live VPS data or external systems
are changed by this branch.
