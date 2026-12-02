# Hi, Jack Club — operations-agent pilot (isolated)

**Product scope and authoritative status:**
[`docs/HI_JACK_OPS_PRODUCT_ROADMAP.md`](../docs/HI_JACK_OPS_PRODUCT_ROADMAP.md).
Unlike this pilot guide, the roadmap distinguishes features tested in code
from features actually deployed and accepted on the VPS.

Status: **R1.3 multichat release candidate, locally tested, not deployed to VPS**.
The owner reported the previous pilot and updater working on the VPS on
2026-12-01; the new six-source module still requires a separate update and
explicit source ID configuration. This module is deliberately independent of the
running Admin Helper, JACKSIDE Bot, `@HJCapp_bot`, rankings, tournament database,
iiko, suppliers and payment accounts. Importing it changes no application routes
or tables. No production service is installed by this branch.

## First scope

- Read **allowlisted** staff chat messages and classify candidate tasks.
- Watch the strategy chat in **read-only** mode for decisions worth reviewing.
- Save candidates in a separate SQLite database with `pending` status.
- Give the verified owner a private `/digest`, `/approve`, `/reject`, `/done`.
- Send an **owner-authored question** to the source operations chat through
  `/ask ID text`, but only after `/approve ID`.
- When separately enabled, ask an autonomous *clarifying question* for an
  actionable message **only in the specifically allowlisted test group**.
  A reply to the bot's question is attached to the task and sent privately
  to the owner. If the answer is unclear, the model may ask one follow-up.
  Hard limits: **2 clarifications per task** and **10 per Moscow day**.
  This does not authorize employee instructions, purchasing or payments.

In this iteration the AI produces structured findings and private letter drafts;
it cannot execute code, access the admin website, contact suppliers or modify
any source system. The independently triggered release worker follows a fixed
Git/systemd workflow, not model-generated instructions.

## R1 management capabilities (opt-in)

`HJOPS_MANAGEMENT_ENABLED=true` adds a complete internal task-control layer:

- Structured assignee and Moscow deadline extracted by GPT only when explicit
  in the source message. Names not grounded in the source are discarded;
  invalid or uncertain dates are not scheduled.
- Task history and owner correction of assignee/deadline.
- Staff completion *reports* that **never auto-approve or close** a task.
- Private owner alert for high-priority items, an idempotent daily brief,
  reminders for owner-approved tasks near their deadlines and private
  escalation when overdue.
- A versioned role/skills book (`ops_agent/skills/*/SKILL.md`) applied to AI
  message extraction, plus owner-approved operational rules in SQLite.
- Shift opening check in the explicitly permitted test chat, shift reports,
  and owner escalation when opening has not been reported by 14:20 MSK.

The manager can only message staff in `HJOPS_ROUTINE_CHAT_IDS`, which must be
an explicitly configured subset of operations groups. In this pilot use only
`-5393155459` (the established test group). There is no tool that pays a
supplier, edits iiko, creates a tournament or imports a ranking.

## R1.1 — owner's private correspondence style

`HJOPS_WRITING_ENABLED=true` adds a **private writing desk** to the same
dedicated bot; it is disabled by default and requires `HJOPS_AI_ENABLED=true`
for GPT-generated drafts. There is no access to email or recipient messaging.

1. In your **private conversation with `@HJackAI_bot`**, paste a genuine
   Hi, Jack Club message or letter you wrote:
   `/style_add Артём, привет! Давай сегодня проверим остатки ...`.
2. Optionally add an explicit preference:
   `/style_rule Не используй канцелярит; пиши коротко и по делу.`
3. Request an original draft:
   `/letter Напиши Илье письмо о проверке напитков к завтрашнему турниру`.
4. If you change the draft, paste your **complete corrected version**:
   `/letter_edit 1 Илья, привет! Проверь, пожалуйста, ...`.
   This explicit correction saves both a revision and a new style example.
   Future drafts use up to six recent owner-approved examples and ten rules.
5. `/letter_show 1` reopens a draft. `/style_list` shows example/rule IDs;
   `/style_forget 1` deletes an example, `/style_forget r1` deletes a rule.
   `/letter_forget 1` deletes a draft, its versions and any style example
   learned from its correction.

This is **example-based adaptation**, not model fine-tuning. The system never
automatically harvests employee or strategic chats, impersonates the owner, or
sends a generated letter to its recipient. The owner copies an approved draft
to the intended channel himself. Model calls use `store=False` and never
receive unrelated club task memory in the style prompt.

The examples and revisions are stored in the separate ops SQLite on the VPS;
protect it and its backups. Deleting a record removes it from future prompts,
but historical backup files retain their copies until their own retention
period expires. **Do not import confidential employer correspondence into the
club's bot database.** Work correspondence should have a distinct, approved
deployment and access boundary if added later.

## R1.2 — clickable owner menu and one-confirmation updates

In the **owner's private chat**, `/start` or `/menu` opens a persistent
Telegram keyboard: **📊 Сводка**, **📋 Задачи**, **✉️ Письма**, **📚 Память**,
**🔄 Обновления**, **❓ Помощь**. The task list includes inline buttons for
approval, rejection and completion. The letter area includes buttons to write
a draft, add a real example or save a style preference; after tapping, the
owner enters the text **without a slash command**.

Every inline callback independently validates the sender's numeric ID **and**
that the chat is the owner's private conversation. Actions are idempotent and
never available to a group or unknown user. Previous slash commands continue
to work. Telegram reply keyboard is shown only in the owner's conversation.

`HJOPS_UPDATES_ENABLED=true` enables `/update` (or **🔄 Обновления**) and
`/update_status`, but only after installing the *separate* root-owned updater
service and timer from `deploy/systemd/`:

1. Owner requests a check; the bot records a durable SQLite request without
   running shell commands. A separate updater fetches exactly the pinned
   project branch from a fixed, verified GitHub remote.
2. The bot sends commit summary and SHA with **🚀 Установить / ❌ Отмена**
   buttons. The owner must confirm that exact request; a moved GitHub branch
   invalidates the approval.
3. The worker tests the candidate in a temporary Git worktree, makes an online
   integrity-checked SQLite backup, updates only this repository, restarts only
   `hi-jack-ops-agent-test.service`, checks health and reports outcome.
4. On failed post-update health, it switches back to the prior code and
   attempts to restart. The backup is retained. Failed rollback, failed Git
   access or a newly required Python dependency may still require SSH recovery.

**Important:** this is not AI executing arbitrary Linux commands, generating
arbitrary git refs, editing GitHub PRs or installing updates without the owner.
The systemd worker never receives the bot's OpenAI/Telegram API keys. Only
the existing dedicated bot has those secrets in its protected env file.

Use the **one-time bootstrap** at
[`deploy/hi-jack-ops-r12-bootstrap.md`](../deploy/hi-jack-ops-r12-bootstrap.md)
and the unified R1+R1.1+R1.2 Telegram acceptance guide. Do not enable the
feature before the independent worker is installed. Never share secret env
files or screenshots containing API tokens; rotate any accidentally exposed key.

## Offline validation (no tokens, no network)

```bash
python3 -m ops_agent.bot --demo
python3 -m unittest discover -s tests -p test_ops_agent_pilot.py -v
python3 -m unittest discover -s tests -p 'test_ops_*.py' -v
```

## R1.3 — six Telegram sources and owner-approved operational learning

Enable only after installing the R1.3 code and determining all intended
numeric IDs. By default, `HJOPS_MULTICHAT_ENABLED=false` and the older bot
operates exactly as before. Source roles are disjoint:

| Source | Environment variable | Permission |
| --- | --- | --- |
| Operations | `HJOPS_OPERATIONS_CHAT_IDS` | Existing owner-approved questions only |
| Leadership | `HJOPS_STRATEGY_CHAT_IDS` | Read-only decisions and risks |
| Dealers + management | `HJOPS_DEALER_CHAT_IDS` | Read-only staff availability and tasks |
| Full club team | `HJOPS_STAFF_CHAT_IDS` | Read-only coordination |
| Club broadcast channel | `HJOPS_CHANNEL_IDS` | Read-only posts, edited posts and captions |
| Linked discussion/comments | `HJOPS_COMMENTS_CHAT_IDS` | Read-only questions, complaints and ideas |

**Owner's R1.3 installation choice (2026-12-01):** do not add the bot to the
club channel and keep `HJOPS_CHANNEL_IDS=` empty. Connect its linked comments
group separately. Channel editorial examples come from an owner-installed
offline JSON file outside Git; optional strategy chat context is also private:

| Setting | JSON format | Consumer |
| --- | --- | --- |
| `HJOPS_CHANNEL_PROFILE_PATH` | `{"style":"...","examples":["..."]}` | Owner-private `/postdraft` only |
| `HJOPS_LEADERSHIP_PROFILE_PATH` | `{"context":"..."}` | Strategic GPT classifier only |

Both files must be regular files outside the public source tree, readable by
the service user with mode `0600`; wrong permissions, unsafe symlinks, invalid
JSON and oversized files are ignored. Do not copy raw management history into
Git. A missing style profile with no observed channel posts causes a clear
private explanation rather than generic copywriting. Direct replies to the
spoken name «Джек» in read-only groups remain **outside this release** until
the owner explicitly approves changed response permissions.

The new owner menu has **🌐 Источники**, **💬 Игроки**, **🧠 Обучение** and **📰 Анонсы**
buttons beside the existing task/writing/update sections.

`/chatid@HJackAI_bot` sent **by the owner** in a group sends its numeric ID
**privately to the owner**, even before that chat is allowlisted. Forwarding a
channel post into the **owner's private bot conversation** reports the channel
ID. Nobody else can use this discovery path. Telegram group Privacy Mode must
be disabled in @BotFather to receive ordinary group messages; after switching
it, re-add the bot to groups. Channel posts are a distinct Telegram update,
and the bot must be added to the channel with minimal available rights.

When opt-in is enabled, the agent stores a bounded copy of new textual messages
or captions for 30 days, preserving the source ID, thread and author if given.
Edited posts update existing observations; Telegram auto-forwards in the
discussion group are not classified as public complaints or duplicate tasks.
Obvious API keys and passwords are redacted from observation storage and
audience analysis. This does **not** make personal data fully anonymous; make
staff aware that the bot is observing work groups and protect the SQLite and
backups accordingly. Telegram bots do not retroactively receive the history
that preceded their joining.

New **owner-private** commands:

| Command | Result |
| --- | --- |
| `/sources` | Show configured source IDs and roles |
| `/signals` | List player questions, complaints and suggestions with message references |
| `/replydraft 1` | Prepare a cautious draft to copy, never send it to the player |
| `/postdraft тема` | Generate an unsent channel announcement using prior posts and verified facts; `📰 Анонсы` opens a plain-text wizard |
| `/learn` | Ask GPT to propose up to three candidate club rules grounded in recorded messages |
| `/learn_approve 1` | Promote one candidate to verified `knowledge` (owner only) |
| `/learn_reject 1` | Reject the candidate without changing policy (owner only) |

Once per Moscow day after 14:00, the bot privately delivers source counts,
audience feedback totals, and GPT knowledge proposals (if GPT is enabled).
Proposals are **never** applied automatically. Public answers and club channel
posts are never sent by this release; iiko, tournaments, ratings, JACKSIDE,
supplier accounts and payments are unchanged. Stored observations are separate
from the established work-items history.

Install and verify once using
[`deploy/hi-jack-ops-r13-multichat.md`](../deploy/hi-jack-ops-r13-multichat.md).

## Test-chat rollout

1. Register a **new, separate** bot in @BotFather (`@HJackAI_bot` was selected).
   Do not send its token in chats
   or commit it to Git. The JACKSIDE notification bot and `@HJCapp_bot` are
   different products and must keep their current tokens/webhooks.
2. Create an isolated Telegram test group, add the new bot and your own account.
   For all-message group monitoring, explicitly configure the bot's group
   Privacy Mode; the default Telegram policy does not expose all group messages.
3. Configure `HJOPS_OWNER_USER_ID` (your personal Telegram **user** ID) and
   `HJOPS_OPERATIONS_CHAT_IDS` (the test group's numeric chat ID). Keep strategy
   and dealer chat IDs empty until read permissions are approved.
   To discover these numbers, first send the new bot a private message and
   mention it in the test group, then run `python3 -m ops_agent.bot --discover-ids`
   with **only** the new token configured. This prints IDs, not message text.
4. Copy `ops_agent/env.example` to a **server-local, non-versioned** environment
   file, restrict its permissions and load it using your normal service manager.
   Do not include production bot credentials in that file.
   Keep `HJOPS_EXPECTED_BOT_USERNAME=HJackAI_bot`: the program verifies the
   token via Telegram `getMe` and refuses to start for any other bot.
5. Keep `HJOPS_SENDING_ENABLED=false` and `HJOPS_AI_ENABLED=false` for the first
   read-only run. Inspect `data/hj-ops-agent.sqlite` and the offline demo.
6. Only after a successful test set `HJOPS_SENDING_ENABLED=true`, start the bot's
   private chat, and use `/digest` and `/approve`. Nothing is sent to a staff
   group unless the owner explicitly invokes `/ask` for an approved item.
   To test autonomous clarification, additionally set
   `HJOPS_AUTO_QUESTIONS_ENABLED=true` and
   `HJOPS_AUTO_QUESTION_CHAT_IDS=-5393155459` (the **existing isolated
   test group only**). Both settings default to off/empty. The bot may then
   ask short informational questions without `/approve` in that group.
   Staff should use Telegram **Reply** on the bot's question; unthreaded
   messages cannot be safely matched to an existing task.
7. Optionally install `openai` and enable `HJOPS_AI_ENABLED=true` once the
   organization authorizes the chosen model and the message data it receives.
   The strategic chat uses offline rules unless separately enabled.

   For a different provider that implements the OpenAI-compatible **Responses
   API**, set `HJOPS_AI_BASE_URL`, `HJOPS_AI_API_KEY` and `HJOPS_MODEL` in the
   root-only environment file. A provider must support `responses.create`,
   `store=false` and strict `text.format` JSON Schema; mere Chat Completions
   compatibility is not sufficient. Without these optional settings, the
   existing OpenAI SDK configuration (`OPENAI_API_KEY`) is unchanged. Check the
   chosen provider's availability and data-processing conditions before use.
   Do not send live employee chats to an unapproved provider.

8. For the **single R1 integrated acceptance run** (rather than separate
   incremental installations), enable these additional non-secret settings:
   `HJOPS_MANAGEMENT_ENABLED=true`,
   `HJOPS_ROUTINE_CHAT_IDS=-5393155459`,
   `HJOPS_AUTO_QUESTIONS_ENABLED=true`,
   `HJOPS_AUTO_QUESTION_CHAT_IDS=-5393155459`.
   Do not add real staff or strategic groups until explicitly approved.

```bash
python3 -m pip install openai   # only required for optional AI classification
python3 -m ops_agent.bot --once
python3 -m ops_agent.bot --poll
```

Use only one poller per bot token. A webhook attached to that same token must be
removed before `getUpdates` can work. Do not do so on any existing production
bot. Keep the service in staging until owner acceptance.

The recommended separate VPS staging service is documented in
`deploy/hi-jack-ops-agent-test.md`; no existing systemd unit is modified.

## Owner commands (private dialog only)

| Command | Effect |
| --- | --- |
| `/help` | Show available commands |
| `/digest` | Review up to ten active tasks and status counts |
| `/approve 12` | Move candidate #12 to approved |
| `/reject 12` | Reject pending candidate #12 |
| `/done 12` | Mark approved candidate #12 complete |
| `/ask 12 Когда доставка?` | Send a labelled reply to the original operations group, only after approval |
| `/board` | List live tasks, assignees, Moscow deadlines and staff completion reports |
| `/assign 12 Артём` | Assign or correct the task owner |
| `/due 12 2026-12-03T18:00+03:00` | Set a precise deadline (Moscow ISO format) |
| `/history 12` | Show recorded task history |
| `/remember OPENING Клуб открывается в 14:00 по Москве` | Store an owner-approved operating rule |
| `/knowledge` | List approved rules; `/knowledge OPENING` to retrieve one |
| `/style_add текст` | Store an actual owner-authored club letter or message as a style example |
| `/style_rule правило` | Add a short owner-approved stylistic preference |
| `/style_list`, `/style_forget ID` | Inspect counts/IDs or delete a sample/rule (`rID`) |
| `/letter цель` | Generate a private, unsent draft using approved examples |
| `/letter_show ID` | Read a stored draft |
| `/letter_edit ID полный исправленный текст` | Save an owner revision and learn from it |
| `/letter_forget ID` | Delete a draft, its versions and derived training sample |
| `/menu` | Open graphical owner-only Telegram menu |
| `/update`, `/update_status` | Check/preview a pinned GitHub version or view latest update (only after updater bootstrap) |
| `/sources`, `/signals`, `/replydraft ID` | Inspect six source roles and audience feedback; draft an unsent response |
| `/learn`, `/learn_approve ID`, `/learn_reject ID` | Propose, approve or reject grounded operational knowledge |

Staff can use `/report 12 Стол готов` in the originating operations group to
submit evidence for review; this **does not** close the task. Employees can
use `/shift open ...` and `/shift close ...` to record shift preparation and
closure. Only the verified owner can approve and finalize tasks.

Commands issued by other users, or from groups, cannot approve actions. The
strategy and dealer chats **never** receive messages from this pilot.

## Data/security properties

- Everything starts disabled: no outgoing Telegram messages or OpenAI calls by
  default. Unknown chats and bot-generated messages are ignored.
- Incoming update IDs and outgoing event keys are deduplicated. A Telegram
  network timeout immediately after a successful send can still create an
  ambiguous delivery; never use this mechanism for payment or rating changes.
- Work items include the source message text, so protect the pilot database,
  backups and server filesystem. New SQLite files are created with owner-only
  permissions on POSIX. Set a retention policy before using production chats.
- AI classification is optional, uses strict JSON schema output and no tool
  permissions. All task findings require the owner's review; auto-clarification
  does not approve any task or authorize other actions. The model's suggested
  question is also checked with deterministic safety rules and length limits.
- Auto-question permissions are separate from regular sending. Enabling them
  without an explicit operations test-chat allowlist fails startup. Questions
  and staff replies are audited in separate SQLite rows. The owner receives
  a private note with the employee's threaded reply; it is not automatically
  treated as task completion. SQLite migration only adds new tables/column.
- The pilot cannot read or alter JACKSIDE rewards, tournament standings,
  player phone numbers, iiko records, staff compensation or supplier orders.
- The R1 migration adds only new SQLite tables; existing work_items, review
  statuses and outgoing queue are preserved. Test backup/restore before the
  single integrated staging deployment.
- The R1.1 writing migration adds separate tables only, retaining the source
  update ID for audit and owner-only corrections. It does not expose a tool for
  delivery, cannot read employee chat history as examples, and is off unless
  `HJOPS_WRITING_ENABLED=true`.
- The R1.2 migration adds Telegram markup metadata, a private composition
  prompt and an audit-backed release-request state machine, without deleting
  history. The updater is an independent systemd service with no model tools,
  fixed Git remote/branch, tests, integrity backup and code rollback.

## Next full releases

1. **R1 + R1.1 + R1.2 — Operational manager, correspondence, UI and updater:** task lifecycle,
   memory, checks, reminders, reports, autonomous clarification and owner-only
   style-aware drafts; integrated acceptance in test chat and owner DM.
2. **R2 — Digital operations:** iiko inventory, supplier-order workflows,
   tournament creation in test/limited admin access with approvals.
3. **R3 — Ranking/JACKSIDE/finance:** guarded iiko export→audits→Excel→import,
   redemption reconciliation and evidence-backed financial reports.
