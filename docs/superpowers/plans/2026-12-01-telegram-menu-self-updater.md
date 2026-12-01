# R1.2 Telegram Menu and Safe Self-Update Implementation Plan

> **For agentic workers:** Implement the entire authorized plan using the available development workflow. For Hi, Jack Ops, use `$hi-jack-ops-developer` and its release ledger. Steps use checkbox (`- [ ]`) syntax for tracking. Do not pause between routine tasks when the user has already authorized the complete change.

**Goal:** Give the club owner an interactive Telegram control panel and one-confirmation deployment of pinned, tested GitHub releases through an independent VPS worker.

**Architecture:** The existing Telegram bot receives owner-only menu text and inline callbacks and saves signed-off update requests to isolated SQLite. A separate root-owned, allowlisted systemd updater checks the fixed GitHub branch, stages and tests an exact commit, backs up SQLite, restarts the isolated bot and verifies its health; on failure it restores the prior code. The AI has no shell access. Both functions are disabled or scoped safely until configured.

**Tech Stack:** Python 3.12 standard library, Telegram Bot API, SQLite, git, systemd, unittest, current `ops_agent` package.

**Spec:** This document and `docs/HI_JACK_OPS_PRODUCT_ROADMAP.md` §4.2 (R1.2).

## Global Constraints

- Only `@HJackAI_bot`, owner ID `234826011`, isolated Kazakhstan VPS and testing group `-5393155459`.
- Owner buttons are private-chat only. No strategic/dealer group sends, free-form command execution, webhooks, or third-party deployments.
- Deployment source is fixed `AIestimGRO/hi-jack-admin-helper-mvp`, branch `feature/hj-ops-agent-pilot-20261201`; exact commit SHA pinned between preview and confirmation.
- Updates disabled by default until the separate worker is installed. No automatic GitHub merges or unapproved payments/ratings changes.
- Never log/echo credentials. Keys exposed in screenshots/chats must be revoked by the owner; do not copy them.
- One manual bootstrap, subsequent updates from Telegram; previous code and SQLite backup retained on failure.

## Review Focus

1. Forged callbacks from a non-owner or group must not approve or deploy anything.
2. Duplicate callbacks/Telegram updates must not schedule duplicate deployments.
3. Remote branch moving after preview must be refused; no silent upgrade to a different commit.
4. Dirty checkout, failed tests, failed restart or incompatible SQLite must abort/roll back with a recorded result.
5. Migrated legacy SQLite must retain existing outgoing history and work items while adding markup/update tables.

---

### Task 1: Interactive owner-only Telegram controls

**Files:** `ops_agent/ui.py`, `ops_agent/core.py`, `ops_agent/bot.py`, `tests/test_ops_ui.py`.

**Interfaces:** `owner_menu()`, `board_markup(store)`, owner navigation aliases, `OperationsAgent.process_callback`, `Store.queue(...,markup=...)`, Telegram callback acknowledgments.

- [x] Step 1: Write failing tests for owner menu payloads, callback authorization, duplicate actions, legacy SQLite migration, and callback acknowledgment.
- [x] Step 2: Run `python3 -m unittest discover -s tests -p test_ops_ui.py -v` and observe RED due to absent capabilities.
- [x] Step 3: Implement typed menu/inline markup and callback processing without any new group permissions.
- [x] Step 4: Run new tests and existing `test_ops_agent_pilot` / `test_ops_manager_v1`; verify GREEN.

### Task 2: Two-stage update requests and independent worker

**Files:** `ops_agent/releases.py`, `ops_agent/update_worker.py`, `ops_agent/core.py`, `tests/test_ops_updater.py`, `deploy/systemd/hi-jack-ops-updater.service`, `deploy/systemd/hi-jack-ops-updater.timer`.

**Interfaces:** `ReleaseDesk.request/confirm/cancel/status`, `RepoUpdater.check/apply`, `run_once`, owner `/update` + `/update_status` and exact-ID confirmation callbacks.

- [x] Step 1: Write failing tests for owner request flow, SHA pinning, source allowlist, no-op/dirty repos, failed tests and rollback using disposable local git repos.
- [x] Step 2: Run tests to observe RED.
- [x] Step 3: Implement SQLite state machine and independent updater with no shell=True, explicit command argv, fixed source and approved ID, staging tests and SQLite backup.
- [x] Step 4: Run tests GREEN; local systemd analyzer could not resolve the VPS-only Python path, so unit runtime validation remains for VPS acceptance.

### Task 3: Documentation, acceptance and single release

**Files:** `ops_agent/README.md`, `ops_agent/env.example`, `deploy/hi-jack-ops-r1-acceptance.md`, `docs/HI_JACK_OPS_PRODUCT_ROADMAP.md`, this plan.

- [x] Step 1: Document one-time updater bootstrap and recovery from missing GitHub access or a failed restart.
- [x] Step 2: Add owner Telegram acceptance scenarios: buttons, pending/approved task actions, release preview, denied foreign callbacks, pinned confirmation, rollback plan.
- [x] Step 3: Run complete ops tests (85 passed), demo, compileall and git diff check; preserve PR #69 in draft and update the status ledger.
- [x] Step 4: Commit and publish the finished R1.2 package to the existing GitHub branch; do not touch VPS without owner-run deployment.

## Verification ledger (local only)

- 85/85 `test_ops_*.py` pass, including real disposable Git repositories and forced service restart failure.
- Offline `--demo` exit 0; `compileall` exit 0; `git diff --check` exit 0.
- `systemd-analyze verify` returned only a missing-executable diagnostic: the VPS path `/opt/hi-jack-ops-agent-test/.venv/bin/python` does not exist in this local container. The unit must be tested on the VPS.
- Repository-wide `pytest` suite was unavailable in this container (`No module named pytest`); this pilot release runs the complete operations-agent unittest suite.
- **Not deployed/accepted on VPS.** The owner must first rotate any keys accidentally shared in screenshots or chats.
