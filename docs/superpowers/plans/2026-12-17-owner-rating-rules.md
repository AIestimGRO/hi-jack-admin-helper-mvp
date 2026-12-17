# Owner rating rules Implementation Plan

> **For agentic workers:** Implement the entire authorized plan using the available development workflow. For Hi, Jack Ops, use `$hi-jack-ops-developer` and its release ledger. Steps use checkbox (`- [ ]`) syntax for tracking. Do not pause between routine tasks when the user has already authorized the complete change.

**Scope:** A cross-domain owner business-decision contract plus its first concrete rating executor extension. Other domain handlers require individual coverage and acceptance; this is not universal execution support.

**Goal:** An authenticated owner can correct the scoring mechanics of a single unpublished tournament from ChatGPT and recalculate its existing job without Telegram participation. AVANGARD counts KO, no bounty points, rating multiplied by 1.2.

**Architecture:** Reuse the versioned rating action, existing owner scope, rule snapshot, SQLite worker and approval journal. Keep immutable source archives and separate final publication approval. Recognize AVANGARD by tournament title; explicit rule overrides remain available to both adapters.

**Tech Stack:** Python, SQLite, existing MCP FastMCP API, pytest/unittest.

## Global Constraints
- Base 5000 or 10000 and grid 10 or 15; independent selections. The owner explicitly supplies table count and prize grid for each targeted tournament.
- KO are counts, bounty multiplier 0, rating multiplier 1.2. No double +20%.
- No new scopes, no publication, no fabricated iiko events, no bypass of unresolved identities, immutable versions and stable idempotency.
- No changes on published/uncertain or in-flight jobs.

## Review Focus
- Explicit AVANGARD no-bounty descriptions must not incorrectly default to bounty; unrelated bonus format must keep existing mechanics.
- Zero bounty multiplier only in KO mode; source bounty data retained.
- Reject stale version, non-owner, changed request ID payload, pending calculation and publication histories.
- Rule edit recalculates same existing job, preserves source hash and audit, invalidates any stale review.
- Expose exact rules in report; MCP tool only with normal owner write gate and rating:prepare.

## Tasks
- [x] Red tests for AVANGARD mechanics, zero bounty scoring, and owner action (stale, authorization, idempotency, job reuse).
- [x] Implement shared rule override with strict validation and archive retention; use same action for MCP and Telegram's mechanics adjustment.
- [x] Add MCP tool `jack_recalculate_rating_rules`, reuse stable request receipt and exact version; enqueue existing job, not publish.
- [x] Expose rules in readback, verify tests including owner/missing Finishgame/points suite. (981 passed and 1 skipped in expanded suite; 7 updater failures reproduced on the unchanged base, 10 MCP tests passed.)
- [ ] Update roadmap and create reviewed branch/PR; deploy only with separately authorized production release and real acceptance.
