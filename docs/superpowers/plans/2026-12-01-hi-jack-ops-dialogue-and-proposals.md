# R1.3 dialogue and task proposals — implementation plan

## Scope and guards

Integrate into the pending R1.3 release; **no VPS deployment before owner approval**.
Only explicitly allowlisted internal Telegram groups can receive dialogue. Channel and
comments remain read-only. Staff (all employees) is different from the four-person
operations group (Alex, Stas, Artem, Ilya). Historical leadership context can be sent
to the strategy dialogue model only, never to the other groups.

## Behavior

1. A direct `Джек, ...`, exact `@HJackAI_bot` mention, or reply to this bot starts
   a scoped conversation. In `strategy`, Jack acts as an engaged brainstorming
   partner: honest counterarguments, alternatives and questions, no unapproved
   decisions. In other internal groups it acts as an operations assistant.
2. Keep the current chat-specific topic active across subsequent human messages,
   without repeated direct calls. For each candidate message, the model decides
   whether it remains the same topic and whether a reply would contribute; topic
   switches or inactivity close the session. Limit bursts and contextual data.
3. In the four-person operations chat, an independently classified *concrete*
   assignment can produce a reply to the source message with buttons to assign
   Artem, assign Ilya, or reject. No automatic approval. Only owner or explicitly
   configured numeric approver IDs can confirm; source chat/role and pending item
   are re-checked when a callback arrives. No automatic external execution.
4. Persist session, suggestion and outgoing state in SQLite; remain idempotent on
   update replay and retry. Never weaken the existing outgoing allowlist for
   unrelated message types.

## Development sequence

1. Write failing unit tests for allowlists, direct starts, topic continuation,
   natural silence/topic drift, source-anchored suggestions and callback security.
2. Add opt-in settings, dialogue state, and strict structured GPT output.
3. Wire processing without changing the existing private-owner review flow;
   filter all new outgoing by event type and destination.
4. Document `.env` requirements and the Telegram privacy-mode prerequisite.
5. Run the full standard-library test suite, compile, demo; update product
   roadmap and release notes; push exactly one integrated feature-branch commit.

## Acceptance scenarios

- Express: `Джек, что думаешь?` → useful reply; two relevant messages →
  continued participation without mention; topic switch → no follow-up;
  unrelated messages hours later → no follow-up.
- Operations: `Артём, проверь остатки воды` → source-threaded suggestion;
  unauthorized callback → unchanged pending item; authorized choice →
  approved item with correct assignee; repeat click → no duplicate.
- Dealer/staff/channel/comments/unknown: no task proposal; channel/comments
  never receive even a dialogue response. Disabled flags retain R1.3 behavior.
- No direct message/action from model may approve strategy, spend money, change
  rankings, or disclose Express history to other groups.
