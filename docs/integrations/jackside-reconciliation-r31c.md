# R3.1C — JACKSIDE closed-card reconciliation

This opt-in extension of integration API v1 is read-only. The existing scopes
and response contracts remain unchanged. The new scope
`vault.reconciliation.read` must be explicitly granted on the source.

GET /api/integrations/v1/vault/reconciliation supports the existing after_id,
limit, since and until conventions. The period is the activation timestamp,
in UTC with an explicit timezone. Only terminal statuses are returned
(redeemed, cancelled, expired). Active cards are not included. A missing
or unusable retained activation code produces a null fingerprint, not a
claim that no iiko operation exists. The endpoint does not expire cards or
alter business state.

For each eligible card with a retained four-ASCII-digit code, including leading
zeros:

    key = HMAC-SHA256(UTF8(service_token), UTF8("jackside/reconciliation/key/v1"))
    fingerprint = hex(HMAC-SHA256(key, UTF8("card:<id>:<four digits>")))

This minimizes exposure in transport and storage; it is not anonymity or
encryption against a holder of the service token (only 10,000 possible codes).
A previously closed card's code may also recur later. Keep the token and
fingerprints out of Telegram, model input, logs, public APIs and the bot's
general cache. Recompute fingerprints after a token rotation. Do not retain
arbitrary iiko free-text comments.

Match an iiko position with a single four-digit comment, using the card ID
and activation interval, the allowed iiko product IDs, nondeleted/nonreturned
status, quantity, and full discount. A service print time is a proxy for
the operation time, not evidence of physical delivery; accounting day and
calendar date can differ. The tested iiko data uses 1 for 100% discount.
Ambiguous codes, missing source data, missing timestamps, unavailable
comments, unapproved mappings or incomplete iiko coverage must produce
review/unknown rather than automatic violations. An active card may be
automatically redeemed by normal application activity later; the read-only
endpoint does not trigger expiration. A successful match confirms recorded
accounting only.

The historical endpoint cannot recover codes that were previously cleared.
It does not replace the ordinary card status, events or ledger endpoints.
No rating rules or Mini App changes are included in this branch.
