# Task routing — original chat, original author

Applies on top of combined R3.1C + Intelligence.
The original Telegram chat and original task creator are immutable task metadata
(r14_origins). Assignee/approver changes never change the report recipient.
For group tasks: display cards, task board and group reminders only in the
original configured working chat. No mirrored STAFF/ALL STAFF task copies.
A report already submitted in that chat is not duplicated there. If a
verified assignee reports in their private bot chat, the report and optional
photo are delivered back to the original group. An optional private copy is
sent only to the original creator (owner or verified team/management member
with private bot access). Unverified or unknown authors are not guessed.
The sender cannot report a task in an unrelated group.
Existing manager review permissions remain; they may inspect tasks on demand,
without automatic copies to all managers. Private-created tasks remain private:
executor uses /start and /tasks; if their DM is not ready, the creator receives
a delivery notice, without publishing private instructions in a group.
Recurring private tasks follow the same rule.
Historical origins are reconstructed from retained observations or the first
private task assignment by a verified manager; if evidence is missing, no DM
copy is sent to a guessed author. The migration cancels pending legacy group
mirrors and resets the existing rendered board signatures. Previously sent
out-of-scope task cards are edited to neutral text without buttons where
possible; existing group boards refresh to scoped contents. Already sent or
forwarded messages/screenshots cannot be erased retroactively.
The separately pinned tournament shift checklist, iiko and JACKSIDE modules
are unchanged. Test actual Telegram permissions and delivered messages after
deployment. Do not treat successful mocked tests as a live Telegram acceptance.
