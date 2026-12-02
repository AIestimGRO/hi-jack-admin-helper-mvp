# Private Profiles for R1.3 Implementation Plan

> **For agentic workers:** Implement the entire authorized plan using the available development workflow. For Hi, Jack Ops, use `$hi-jack-ops-developer` and its release ledger. Steps use checkbox (`- [ ]`) syntax for tracking. Do not pause between routine tasks when the user has already authorized the complete change.

**Goal:** Give R1.3 club-channel drafting an offline style profile and strategic analysis a compact private context without publishing leadership archives or adding the bot to the channel.

**Architecture:** Two optional owner-installed JSON files outside the public Git tree. A bounded, permission-checked reader feeds only the two existing read-only GPT paths; the rest of the Telegram authorization and update flow is unchanged.

**Tech Stack:** Python 3.12, stdlib `json`, `pathlib`, `stat`, SQLite; `unittest`.

**Spec:** `docs/HI_JACK_OPS_R13_PRIVATE_PROFILES_SPEC.md`.

## Global Constraints

- Private archives, human identities outside existing public docs, and actual profile contents must not be committed.
- Both feature settings are opt-in, and existing R1.3 tests must continue passing.
- Only read owner-installed files, never write, publish, or send content from profiles directly to chats.
- Keep `HJOPS_CHANNEL_IDS` empty in the deployment variant chosen by the owner; do not infer channel membership from a profile.
- No changes to iiko, ratings, JACKSIDE, finances, or staff permissions.

## Review Focus

1. Invalid JSON, absent file, or malformed array: fail closed with no leaked data — covered in Task 1.
2. Permission/world-readable/symlink file: reject on Linux — covered in Task 1.
3. No channel configured, no fallback observations: style editor still works from owner-installed profile — covered in Task 2.
4. Strategy context never contaminates operations/public reply prompts — covered in Task 3.
5. Incomplete profile must not be mistaken for approved current tournament facts — covered in Task 2.

---

### Task 1: Safe private profile reader

**Files:**
- Create: `ops_agent/private_profiles.py`
- Test: `tests/test_ops_private_profiles.py`

**Interfaces:**
- Produces `load_private_profile(path: Path | None, allowed_keys: frozenset[str]) -> dict[str, object]` with bounded strings, type-checked examples, safe empty fallback.

- [x] **Step 1: Write tests** for valid `0600` JSON, unreadable/missing files, symlinks, `0644` permissions, too-large payloads, and malformed content.
- [x] **Step 2: Run** `python3 -m unittest tests.test_ops_private_profiles -v`; observed the expected missing-module error.
- [x] **Step 3: Implement** `load_private_profile`; return `{}` without logging private bytes on rejection.
- [x] **Step 4: Re-run** the same tests until green.
- [x] **Step 5: Commit** with Task 2+3 after the whole scoped change verifies.

### Task 2: Club editorial profile with no channel connection

**Files:**
- Modify: `ops_agent/core.py`, `ops_agent/multichat.py`
- Test: `tests/test_ops_multichat.py`

**Interfaces:**
- `Settings.channel_profile_path: Path | None`, environment `HJOPS_CHANNEL_PROFILE_PATH`.
- `MultichatDesk.post_draft(brief, analyzer)` uses style and sample texts from `load_private_profile` while preserving existing writer signature and approved rule constraints.

- [x] **Step 1: Write integration tests** with empty `channel_chat_ids` and valid/missing file; capture the arguments passed to a fake writer, assert private target and no channel observation.
- [x] **Step 2: Run** the affected tests and observe the expected settings failure.
- [x] **Step 3: Implement** setting and profile-aware draft with bounded examples/rules; never make profile strings source-of-truth for scheduling facts.
- [x] **Step 4: Re-run** the affected tests until green.
- [x] **Step 5: Commit** with Task 1+3 after full verification.

### Task 3: Leadership-only compact context

**Files:**
- Modify: `ops_agent/core.py`, `ops_agent/ai.py`
- Test: `tests/test_ops_private_profiles.py`, `tests/test_ops_multichat.py`

**Interfaces:**
- `Settings.leadership_profile_path: Path | None`, environment `HJOPS_LEADERSHIP_PROFILE_PATH`.
- `OpenAIAnalyzer.set_leadership_context(text: str) -> None`; apply only to `analyze(..., strategic=True)` with 1600-char cap.

- [x] **Step 1: Write tests** for context only on strategic Responses API request and no disclosure to operations analyzer or owner-visible outgoing messages.
- [x] **Step 2: Run** tests and verify failure due to missing behavior.
- [x] **Step 3: Load** validated context once when agent starts, and pass only to strategy-capable analyzer. Mark it as historical reference, never a permission grant.
- [x] **Step 4: Re-run** tests until green.
- [x] **Step 5: Commit** after the R1.3 scoped suite succeeds; full monorepo suite is blocked by missing `pytest` in this environment.

### Task 4: Deployment documentation and ledger

**Files:**
- Modify: `ops_agent/env.example`, `docs/HI_JACK_OPS_MULTICHAT_SPEC.md`, `deploy/hi-jack-ops-r13-multichat.md`, `docs/HI_JACK_OPS_PRODUCT_ROADMAP.md`.

**Interfaces:** Validated external JSON files are staged separately from Git before the single R1.3 update.

- [x] **Step 1: Document** two paths, installation permissions, `HJOPS_CHANNEL_IDS=` and ownership of profile updates.
- [x] **Step 2: Verify** all changes, `python3 -m unittest discover -s tests -p 'test_ops_*.py' -q` (122 OK), `python3 -m compileall -q ops_agent`, and `git diff --check`.
- [x] **Step 3: Commit** public source only and report exact status (in code vs installed).

## Execution ledger — 2026-12-01

- Verified TDD red→green for file reader, offline editor, and leadership-context isolation.
- R1.3 scoped suite: 122 tests, OK; `compileall`, offline demo, `git diff --check`: OK.
- Attempted full monorepo `python3 -m pytest -q`: environment has no `pytest`; it is not reported as passing.
- Real Telegram, server-installed private JSON, and updater deployment remain pending owner acceptance.
