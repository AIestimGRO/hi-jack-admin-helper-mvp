# Hi, Jack Club — operations-agent pilot (isolated)

**Product scope and authoritative status:**
[`docs/HI_JACK_OPS_PRODUCT_ROADMAP.md`](../docs/HI_JACK_OPS_PRODUCT_ROADMAP.md).
Unlike this pilot guide, the roadmap distinguishes features tested in code
from features actually deployed and accepted on the VPS.

Status: **local/test pilot only**. This module is deliberately independent of the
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

In this iteration the AI produces only structured findings; it cannot execute
code, access the admin website, contact suppliers or modify any source system.

## Offline validation (no tokens, no network)

```bash
python3 -m ops_agent.bot --demo
python3 -m unittest discover -s tests -p test_ops_agent_pilot.py -v
```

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

## Next implementation increments

1. Test-group acceptance: message classification, owner digest, approval,
   owner-authored question and bounded autonomous clarification.
2. Verified read-only source integrations for tournament templates and iiko
   reports, with no production writes.
3. Ranking-audit workflow: Finish Game evidence, top-15 escalation, JACKSIDE
   redeemed reward-code reconciliation and before/after import diff.
4. Only then add restricted tournament-creation and supplier-order tools,
   each protected by explicit permissions, audit logs and human approval rules.
