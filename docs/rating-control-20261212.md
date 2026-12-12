# JACK Rating Control — December 12, 2026

## Authority and reporting

Ready calculation: send the owner the exact Excel with owner-only approval buttons; send Artem a private informational copy of the same artifact without approval buttons. Employee confirmation is not a publication gate. Current-version delivery is allowed after owner approval, including verified status; no stale artifacts or unauthorized recipients. Blocked calculations keep their existing review workflow. A queued document is not a delivered document; verify the Telegram receipt.

- Artem: `/jc_excel TOURNAMENT_ID` in the private bot chat.
- Owner: `/jc_excel_artem TOURNAMENT_ID` to queue a private copy without changing approvals or ratings.
- Owner: `/jc_excel TOURNAMENT_ID` can also retrieve a verified calculation as a read-only copy.

## Relative elimination order

Only the authenticated owner may submit a correction. Reply to the latest owner Excel with:
- `Джек, порядок вылета: exact nickname of later elimination | exact nickname of earlier elimination`
- `Джек, «later nickname» вылетел сразу после «earlier nickname».`

Alternatively use `/jc_finish_order TOURNAMENT_ID later nickname | earlier nickname`. Exact unambiguous report name, active nickname or username; no fuzzy identity guesses. Both players and all Finishgame rows must resolve uniquely in the verified report. If the order already matches, no new calculation is needed. This release intentionally refuses unresolved ties/identity or missing/duplicate Finishgame cases; resolve those through the existing review workflow first.

The calculation moves the first player immediately after the second in chronological elimination order, preserving the relative order of every other participant. Use the existing Finishgame time slots solely as a local ordering permutation, never claim they are corrected actual iiko timestamps. Preserve raw event archive, entry/re-entry/add-on, bounty/KO, original rule parameters, bank and kills. Bind to the exact archive, source-row identifiers, revision, raw source hash, and current immutable workbook. Recompute and provide changes to places/points privately. No automatic publication.

For already verified production ratings, verify previous publication receipt and compare the current Mini App registrations with the previous preview. Preserve the prior revision/receipt and require replacement preview to match the exact player set and point deltas, no knockout delta or unrelated changes, and prior total evidence. Before apply, revalidate the external baseline, archived preview, source/rules and owner approval; use the existing idempotency and after-write verification path. Uncertain writes must be reconciled, not replayed as a new calculation. The three-column import contract remains unchanged; no iiko edits or Mini App schema/API changes.

Acceptance: passing tests and deployment are separate from real owner correction and publication acceptance. No historical tournament is changed during testing.
