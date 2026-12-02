# Owner Writing Style — R1.1 Implementation Plan

> **For agentic workers:** Implement the entire authorized plan using `$hi-jack-ops-developer`, with tests and a release ledger. Do not pause between routine tasks.

**Goal:** Give the owner a private Telegram writing desk that learns his Hi, Jack Club correspondence style from explicitly submitted messages and corrections, generates reviewable drafts, and never sends letters on its own.

**Architecture:** Add an isolated, owner-only writing module backed by the existing pilot SQLite. Writing samples, preferences, drafts and revisions have separate tables; the OpenAI Responses API produces draft text without tools. The owner gives samples explicitly and a corrected draft becomes a new example only through an explicit correction command. No external email connector or operational group message uses this profile.

**Tech Stack:** Python 3.12 standard library, existing `openai` optional dependency, SQLite, Telegram command handler, `unittest`.

**Spec:** Product roadmap `docs/HI_JACK_OPS_PRODUCT_ROADMAP.md`, owner instruction of 2026-12-01.

## Global Constraints

- Dedicated `@HJackAI_bot`; owner private chat only, verified by configured sender ID.
- Owner's other employer's data must not be ingested or mixed with club operations without a separately designed environment.
- No reading group conversations to infer the owner's style; examples require an explicit owner action.
- No outbound email/letter delivery. Drafts are privately shown to the owner, not sent to recipients.
- `HJOPS_WRITING_ENABLED=false` by default, safe for unupgraded deployments.
- Existing SQLite tables/history and R1 task behavior must be preserved.
- API `store=False`, no key or letter content in logs, bounded examples/context, deletion capability.
- Generated text must not invent commitments, fees, dates, attachments or facts missing from the brief.

## Review Focus

1. A group participant or an unrelated private sender cannot train the profile, see examples, or generate drafts.
2. Duplicate Telegram updates cannot duplicate samples, corrected letters or drafts.
3. Missing model/disabled flag causes a helpful owner-only response, never a network action.
4. Corrections influence the *next* generated draft while prior content stays owner-private.
5. Removal of a sample or draft removes it from future model context; old operational tables survive migration.

## Task 1: Training and reviewable writing records

**Files:** Create `ops_agent/writing.py`, `tests/test_ops_writing.py`.

**Interfaces:** `WritingDesk(settings, store, writer)`; `owner_command(command, text, update_id) -> str`.

- [x] Tests first: SQLite migration, sample add/list/forget, rules, draft revisions and explicit learning, dedupe, bounded context.
- [x] Run tests and observe the expected RED failure before implementation.
- [x] Implement separate writing tables and owner commands with deterministic input validation.
- [x] Verify tests pass, including persistence after reopening SQLite.

## Task 2: Private Telegram and AI draft integration

**Files:** Modify `ops_agent/core.py`, `ops_agent/ai.py`, `ops_agent/bot.py`; create `ops_agent/skills/writing-style/SKILL.md`; extend tests.

**Interfaces:** `OpenAIAnalyzer.draft_letter(brief, examples, rules) -> str`; `/style_add`, `/style_rule`, `/style_list`, `/style_forget`, `/letter`, `/letter_show`, `/letter_edit`, `/letter_forget`.

- [x] Tests first: owner-only, no group action, feature flag, dedupe, private destination, model call context, `store=False` and no external sends.
- [x] Run targeted tests RED and note missing behavior.
- [x] Implement GPT drafting with bounded few-shot examples and clear boundaries between input data and model instruction.
- [x] Add owner commands, help text and environment switch; verify full pilot regression suite.

## Task 3: Release completeness

**Files:** Update `ops_agent/README.md`, `ops_agent/env.example`, roadmap, release notes.

- [x] Document exact owner command examples and privacy/retention guarantees.
- [x] Report feature as **in code** until VPS deployment and test-chat acceptance.
- [x] Run full dedicated ops tests, demo, compile checks and git diff review.
- [x] Prepare one combined R1 + writing-desk deployment/rollback instruction; do not touch VPS without an authorized connection.

## Acceptance

Owner can paste several authentic Hi, Jack Club messages into private chat, ask for a new letter in that style, correct it with one command, generate another draft influenced by the correction, and remove unwanted examples. Nothing is sent outside owner DM, and unrelated club/task behavior is unchanged.

## Verification ledger

- 2026-12-01: 57/57 dedicated ops unit/integration tests green; `python3 -m ops_agent.bot --demo` completed without network sends; `compileall` succeeded. This is **code-level verification**, not live OpenAI/Telegram acceptance.
- Remaining deployment gate: install the combined R1 + R1.1 candidate on the isolated Kazakhstan VPS according to `deploy/hi-jack-ops-r1-acceptance.md`, verify the five R1 scenarios and the letter-training scenario, then update the roadmap status.
