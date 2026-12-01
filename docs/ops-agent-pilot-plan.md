# First pilot: Hi, Jack operations AI — implementation and acceptance plan

> Historical R0 pilot document. For the current R1 release candidate, actual
> deployment status, accepted permissions, and future R2/R3 integration scope,
> see `docs/HI_JACK_OPS_PRODUCT_ROADMAP.md` and
> `deploy/hi-jack-ops-r1-acceptance.md`.

## Existing infrastructure found

`hi-jack-admin-helper-mvp` already contains Telegram notification scheduling,
delivery infrastructure, JACKSIDE quiz/reward functions and ranking modules.
The existing JACKSIDE Bot and `@HJCapp_bot` serve other purposes and must not
be repurposed for internal employee chat monitoring.

This pilot is an isolated `ops_agent/` module with a dedicated token, separate
SQLite database, no changed production imports and no deployment services.

## First pilot responsibilities

| Responsibility | Observe | Draft | Automatic external action |
| --- | --- | --- | --- |
| Staff discussion | Yes, in allowlisted chats | Task candidates | None |
| Strategy chat | Read-only, separately allowlisted | Decision reminders | Never post |
| Owner summary | Yes | Summaries | Private reply when enabled |
| Staff follow-up | Yes | Owner composes `/ask` | Only after owner approves task |
| iiko stock or revenue | Not connected | Future | Never in pilot |
| Tournament creation/rating | Not connected | Future | Never in pilot |
| Supplier orders/payments | Not connected | Future | Never in pilot |

## Acceptance criteria

1. A Telegram message from an unknown chat never creates an item or response.
2. A group participant cannot approve work or cause a message to be sent.
3. A strategic message may be flagged but never posted back to strategy chat.
4. Re-delivery of an update does not create duplicate tasks.
5. Sending disabled means no Telegram response is queued for later surprise
   delivery when sending is enabled.
6. Approved items can be followed up in the **operations** group only through
   a private, explicitly owner-issued `/ask`.
7. Unit tests and an offline demonstration run without tokens or network.

## Data and access to be supplied at connection stage

- Dedicated new Telegram Bot Token, configured directly on the destination
  server; **do not paste it into ChatGPT**.
- Telegram numeric owner user ID.
- Numeric IDs for an initial isolated test group, and eventually allowlisted
  operational/strategic/dealer chats (the latter two read-only).
- Selected staging server and a writable private storage location.
- Optional `OPENAI_API_KEY` managed as a server secret, if external AI message
  analysis is authorized and enabled.

## Explicitly deferred

- Changing live rankings or historical results.
- Choosing Finish Game times based only on a model's inference.
- Issuing supplier purchase orders, approving invoices or making payments.
- Creating tournaments in production, modifying server databases or shipping
  code to the deployed service.

Later, any ranking workflow must keep an import snapshot, reconcile the iiko
source data and redeemed JACKSIDE reward codes, flag possible top-15 changes,
and obtain approval before replacing tournament-specific results.
