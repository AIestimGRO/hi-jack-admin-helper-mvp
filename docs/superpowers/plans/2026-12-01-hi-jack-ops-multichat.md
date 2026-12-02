# Hi Jack Ops Multichat Implementation Plan

> **For agentic workers:** Implement the entire authorized plan using the available development workflow. For Hi, Jack Ops, use `$hi-jack-ops-developer` and its release ledger. Steps use checkbox (`- [ ]`) syntax for tracking. Do not pause between routine tasks when the user has already authorized the complete change.

**Goal:** Six isolated Telegram source roles, safe observation history, public feedback triage, and owner-approved learning in one release.

**Architecture:** Extend existing `Settings`/`OperationsAgent` authorization and update parsing; isolate storage and public feedback/learning in `ops_agent/multichat.py`. Reuse the current SQLite/outbox and model-without-tools pattern. No new external service or read/write access to the club applications.

**Tech Stack:** Python 3.12 stdlib, SQLite, existing OpenAI Responses API and Telegram long polling, unittest.

**Spec:** `docs/HI_JACK_OPS_MULTICHAT_SPEC.md`.

## Global Constraints

- `HJOPS_MULTICHAT_ENABLED=false` by default; only explicitly listed chat IDs can be observed.
- Non-operations sources can never receive agent messages; public posting/replies prohibited.
- Memory proposals never become rules without owner private `/learn_approve`.
- Preserve existing SQLite and operational task behavior; content retention 30 days.
- New capabilities affect only the isolated `@HJackAI_bot` pilot, not production apps.

## Review Focus

- Channel post lacks `from`: accept authorized `channel_post` without trusting forged group updates (Task 2).
- An edited post or repeated update duplicates messages: update by `(chat_id,message_id)` and test both (Task 2).
- Group discussion auto-forwards channel post: do not create an extra public signal/task (Task 2/3).
- A player or dealer submits `/learn_approve` or calls `/replydraft`: no effect (Task 4).
- A model invents evidence IDs or commands in quoted chats: reject without approval (Task 4).

---

### Task 1: Isolated routing and owner chat discovery

**Files:** Modify `ops_agent/core.py`, `ops_agent/bot.py`, `ops_agent/env.example`; test `tests/test_ops_multichat.py`.

**Interfaces:** `Settings.source_role(chat_id:int, chat_type:str)->str|None`; owner group `/chatid` reports only numeric ID to owner privately; owner-forwarded channel post reveals source ID privately.

- [x] Write `test_six_roles_require_opt_in_and_disjoint_ids`, `test_owner_only_chatid_in_unknown_group`, `test_channel_forward_discovery`.
- [x] Run `python3 -m unittest discover -s tests -p 'test_ops_multichat.py' -v`, confirm missing feature failures.
- [x] Extend validated config and create a narrow chat-discovery path with no processing of unknown content.
- [x] Rerun tests and existing ops tests; ensure no new outbound destinations.

### Task 2: Safe observations, comments threading and channel updates

**Files:** Create `ops_agent/multichat.py`; modify `ops_agent/core.py`, `ops_agent/bot.py`; test `tests/test_ops_multichat.py`.

**Interfaces:** `MultichatDesk.record(message:dict,role:str,update_id:int,edited:bool=False)->int|None`; `MultichatDesk.daily_tick(now:datetime|None=None,analyzer:object|None=None)->int`; new observation tables created non-destructively by `MultichatDesk`.

- [x] Write tests for six roles, channel caption without sender, edit-in-place, auto-forward linkage, duplicate update and unconfigured source.
- [x] Run red tests; confirm they fail due missing API.
- [x] Implement allowlisted ingestion, `channel_post`/`edited_channel_post`/`edited_message` polling and 30-day text retention.
- [x] Run green tests and existing tests; verify strict outbound allowlist is unchanged.

### Task 3: Audience signals and safe channel/player drafts

**Files:** Modify `ops_agent/multichat.py`, `ops_agent/ai.py`, `ops_agent/core.py`; test `tests/test_ops_multichat.py`.

**Interfaces:** `MultichatDesk.feedback()->str`; `MultichatDesk.reply_draft(signal_id:int)->str`; `MultichatDesk.post_draft(brief:str,analyzer:object)->str`; optional `OpenAIAnalyzer.analyze_audience(text:str)->dict` with local conservative fallback and `OpenAIAnalyzer.draft_channel_post(brief,examples,rules)->str`.

- [x] Write tests for complaint/question/suggestion classification, thread/source attribution, public reply forbidden, comment privacy, repeat dedup and owner-only post drafts.
- [x] Run red tests to confirm failing contract.
- [x] Add owner-only `/signals` and `/replydraft` backed by bounded, source-linked cases; no public send capability.
- [x] Run green and regression tests.

### Task 4: Proposed knowledge, owner confirmation, daily private summary

**Files:** Modify `ops_agent/multichat.py`, `ops_agent/ai.py`, `ops_agent/core.py`, `ops_agent/bot.py`; test `tests/test_ops_multichat.py`.

**Interfaces:** `OpenAIAnalyzer.suggest_rules(observations:list[dict])->list[dict]`; `MultichatDesk.learn(analyzer)->str`; `MultichatDesk.review(id:int,approve:bool,owner:int)->str`.

- [x] Write tests for unapproved knowledge isolation, model-hallucinated evidence rejection, owner-only approvals, no-GPT fallback, daily private digest idempotence, retention and old database migration.
- [x] Run red tests.
- [x] Implement proposals from a bounded last-30-day observation batch, evidence validation, confirmation and summary.
- [x] Run green and regression tests.

### Task 5: Single-deploy handoff and evidence

**Files:** Modify `ops_agent/README.md`, `docs/HI_JACK_OPS_PRODUCT_ROADMAP.md`; create `deploy/hi-jack-ops-r13-multichat.md`.

- [x] Exercise full `python3 -m unittest discover -s tests -p 'test_ops_*.py' -v` and `python3 -m ops_agent.bot --demo`.
- [x] Run migration on a SQLite copy and check integrity/legacy rows.
- [x] Record local-only verification and explicit VPS manual acceptance steps; one update and rollback, no secrets.
- [x] Review diff/status and commit/push to the existing feature branch; if blocked, report exact limitation instead of claiming deployed.

## Release ledger — 2026-12-01

- **В GitHub:** `a9da622a16d551d1b33455ddfbfe3fdb77cfdb9f`,
  дерево `75586f8c10e208b2cea7d4d3a5f89382d8617258` — точная проверенная
  копия локального релизного дерева. Терминальный push не имел учётных данных;
  загрузка выполнена через подключённый GitHub-интерфейс с проверкой SHA.
- **Тесты:** `114 tests, OK` для `test_ops_*.py`; офлайн-демо,
  `compileall`, `git diff --check` — OK. Красные тесты были наблюдены до
  реализации новых функций.
- **Весь монорепозиторий:** `unittest discover -p '*.py'` — импортные ошибки
  из-за отсутствующих `pytest`, `jinja2`, `itsdangerous` в локальной среде;
  изменения касаются только изолированного `ops_agent` и документации.
- **На VPS:** R1.3 ещё **НЕ установлен** и реальные ID рабочих чатов не
  подключены; требуется единое `/update` через текущий updater и приёмка по
  `deploy/hi-jack-ops-r13-multichat.md`.
