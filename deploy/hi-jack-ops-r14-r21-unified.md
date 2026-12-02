# Hi Jack Ops R1.4 + R2.1 — unified candidate

Base: `4b87771d8ab6c084e408cdb7a96f68c9f5ea4938`, accepted R2.1 read-only iiko.
R1.4 uses the same work_items, task_details, audit, and knowledge tables;
new r14_* tables are additive. No iiko module, iiko scheduler, report destination,
or integration credentials are modified. No database or VPS deployment in this release preparation.

## R1.4 operations

- Explicit owner activation: in a private chat, `/team_setup ID_ARTEM ID_ILYA`.
  Real IDs are never placed in Git. Requires management, multichat, and explicit
  STAFF task-suggestion IDs. Existing verified task approvers can manage
  operational tasks, but do not inherit owner-only releases, private iiko
  commands, or learning approval.
- Artem and Ilya both operate the club when alone. In STAFF, their own confirmed
  "на месте", "я на работе", "пришёл" etc. record actual arrival by Moscow day.
  "опаздываю", "через 20 минут", "буду в 14:30" record lateness/ETA, not arrival.
  If nobody reported arrival or lateness at 14:00, ask the operational STAFF group once. An unrelated ETA outside opening time does not establish a shift.
  At or after 14:20 within the opening hour, if still no arrival, notify owner once, including known ETA. Missing confirmation is not
  proof of absence. `/onshift` shows actual known state, no invented roster.
- If one is confirmed, a generic approved shift task can go to that person.
  If two are confirmed, explicit tournament/admin vs bar/hookah keywords suggest
  the relevant specialization. Unknown/ambiguous responsibility stays unassigned.
  Personal assignments never silently transfer. On explicit departure of a
  shift-scoped assignee, propose handoff to management rather than silently moving it.
- Approved operational tasks (not iiko or Express private tasks) have cards
  in STAFF and all staff. The latter excludes obvious sensitive payroll/credential
  topics. Card updates and boards use Telegram message edits. Pin is best effort
  and needs bot permission. Employee private messages require each employee to
  start the bot once. The existing group delivery allowlist remains separate.
- Buttons: accept, report, request deadline change, issue. Group reports must be
  a reply to the bot prompt; /report ID text is also accepted from the assigned
  user. Photos may be sent as a reply and are routed privately to verified managers,
  not to the full group. Only managers close or return a task. Deadline requests
  require managerial approval. Actor and assignment history are stored. Old report-review and deadline-request buttons cannot act on newer reports/requests.
- Private /r14_tasks or /mytasks, /onshift; /newtask Артём | текст (or Илья / смена),
  then confirmation. /assign ID имя, /due ID ISO, /history ID, /approve ID, /done ID.
  Stas uses the same task controls after starting the bot and being in the existing
  verified task-approver list. Legacy owner /board and iiko commands remain intact.
- Reminders: assignment, daily 13:30 Moscow, 1 hour before deadline, 30 min overdue,
  manager escalation after 24 hours and each day thereafter. Employee reminders stop
  on report. Prefer private if started, otherwise mention in STAFF. No reminder
  targets public channel, comments, Express or dealer-only groups.
- Recurrence: /repeat daily 17:00 Артём | текст (weekly also supported; weekday of
  creation, 17:00 creation time, not a deadline). /repeats and /repeat_stop ID.
  No historical catch-up. Occurrence generation is idempotent.
- Private owner dialogue: ordinary questions use GPT with bounded recent own chat
  context and approved club rules; no arbitrary model tools. "Джек, поставь задачу
  Артёму: ..." creates a pending task; "покажи задачи", "кто на смене", and
  "назначь задачу #N Артёму" supported by explicit patterns. "Запомни ..." creates
  a confirmation card before changing knowledge. /knowledge_find TEXT (lexical search),
  /knowledge_edit KEY TEXT and /knowledge_delete KEY (confirmed). The shared rule
  becomes available in club discussions; private history stays private.

## Combined test and deploy gate

Run from the exact candidate commit:
```bash
python -m pytest -q -p no:cacheprovider tests/test_ops_*.py
python -m compileall -q ops_agent
python -m ops_agent.bot --demo
```
All R1/R1.4 and R2.1 tests must pass before moving the working branch.
The existing /update worker already stages pytest on every test_ops_*.py.
No server action now. When explicitly authorized, /update displays the branch
commit and owner confirms. Team activation is a separate private Telegram
command, not a second software deployment. iiko stays read-only and requires
its existing configuration; the code release does not install its services.
Verify actual Telegram delivery/pinning, report/photo, task handoff and 14:00
attendance in controlled chats before broad operational acceptance.
