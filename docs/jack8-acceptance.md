# JACK 8 — unified owner control and grounded execution

Owner decision 2026-12-05. One coordinated release, no intermediate production installations. No user creation in Mini App, no account lifecycle or registration changes, no Telegram profile creation, no new user write API. Existing manual result import for tournament 126 has been completed by owner; do not overwrite it as part of testing or deployment.

## Authority
- An authenticated, explicit owner approval of an exact operation/revision is sufficient in every domain. No employee approval, artificial employee approval record, or employee veto after owner approval. Employee feedback and task execution remain possible. Preserve operation scope, stale-state checks, technical invariants, idempotency, audit, safety and separate credentials.
- Review all existing approval paths, not only rating. Implement owner-only review envelope on both sides of rating API, without changing the existing rating row format. Do not impersonate an employee or weaken identity checks.
- No unrestricted Mini App server access. Coordinate a reviewed backend change and narrowly scoped permission configuration with its administrator. HTTP 403 for #126 is observed; exact configuration cause still needs verification. No wildcard permissions by assumption.

## Context and execution
- Persistent domain-neutral operation context: exact object/revision, confirmed facts and provenance, unresolved questions, progress/checkpoints; distinguish user statements, tool results and inferred hypotheses.
- Follow-up questions resume the relevant operation without requiring repeated details or a separate mission for each turn. Expiring an approval must not erase confirmed facts. Conflicts require explicit clarification, not silent replacement.
- Read evidence first, use deterministic tools for arithmetic and existing known workflows, then model only for necessary interpretation under existing budget. A read-only count must not be blocked by a publication approval. Failed tool steps must surface actual blocker and recover only within safe bounded limits.
- Generalize across rating, inventory, schedules and tasks. No special-case Dima-only handlers.

## Rating and iiko
- Resolve exact verified player/order scope and fetch all game positions, not just issue rows; preserve raw archive.
- One confirmed session: earliest valid primary Entry, latest valid Finishgame; sum valid Re-entry/Add-on and bounty rows. Later Entry may be duplicate or real Re-entry; confirmed explicit distinction must be represented in source-bound correction, never guessed.
- Unidentified player remains a separate participant in bank and place calculation when gaming evidence supports it; exclude only from Mini App import by explicit owner decision. No fake phone or new user. Actual places are used internally to calculate earned points for every participant; retain the existing three-column Mini App import (Phone, ИГР Рейт, ИГР Кил). Do not add a place field or change existing storage. The owner clarified this on 2026-12-05. Ambiguous identity remains unresolved until owner decision.
- Prize-place grid and base bank are independent tournament parameters. Do not infer the grid solely from table count. HI ROLLERS #126 owner said 10 prize places and include unidentified player's game positions in bank; do not infer base bank from this statement. Test both 5000 and 10000 bases separately, do not modify #126.
- Verify actual iiko OLAP dish-comment field from metadata and real read-only scoped report; don't assume Comment. Match exact order; normalize phone locally, avoid leaking contacts in Git, logs or model input.
- Detect external/manual publication and reconcile safely without replaying stale jobs.

## Acceptance gates
1. Replay exact dialogue structure from screenshots: one operation, owner explains two orders, asks count (including typo), confirms later entry is real re-entry. Deterministic result: one Entry, four Re-entry (three explicit plus reclassified Entry), latest Finishgame 01:17:04, three green bounties; no write on a read question. No unnecessary employee approval. Unknown participant stays separate.
2. Test ambiguous duplicate vs real re-entry, identity conflicts, stale revision, out-of-order replies, repeated approvals, timeouts, retries, source drift, unavailable tools and duplicate deliveries. Test cross-domain context continuation.
3. Independent bank/grid, unidentified participant retained in bank/place but not published, zero/zero participants, manual publication, transaction verification and owner-only API permissions.
4. Full regression on OPS and narrowly scoped backend authorization, synthetic end-to-end including negative auth cases, read-only production checks, backups and coordinated deployment plan. Actual live dialogue acceptance required; test count alone does not establish success.
5. Existing API budget 1 USD/day, 31 USD/month unchanged. No local AI, shadow mode, fallback or model switch without separate explicit approval. No retired technical services re-enabled.

This document is a release contract, not evidence that implementation is complete.

## Scope correction (owner, 2026-12-05)
Calculation, dialogue and authority orchestration belong to JACK. No Mini App changes to results, accounts, schema, OLAP adapter or new endpoints. The only necessary backend patch is accepting an authenticated owner-only rating review alongside legacy approval envelopes. Verify existing tournament allowlist and OLAP comment field as configuration, not a feature expansion. Keep the existing transport and data contract.
