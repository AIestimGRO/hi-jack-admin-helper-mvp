# JACK Intelligence — independent release candidate

Base: R2.2 054fadd5fd0a0f27f2ff3950375a3422b957c88a.
Branch: feature/hj-ops-memory-vision-shift. Do not fast-forward the live branch
until JACKSIDE's current branch has been reviewed and merged in a separate
integration candidate. Shared hooks core.py/bot.py require manual reconciliation.
Do not install directly from this branch. Existing iiko, JACKSIDE, updater,
credentials, and live VPS services are untouched. All new tables are additive.

## Memory 2.0

- Explicit self-introductions ("Джек, меня зовут Роман", "зови меня Рома")
  persist per internal chat and Telegram sender ID. The display name from
  Telegram is labeled as such. Known owner and R1.4 employee IDs take priority.
  Self-claimed names grant no permissions. Owner /people and /person_set ID | Имя
  confirm a name without changing rights. Role assignments remain in existing
  settings/team records; do not infer identities from group membership.
- Recover recognizable introductions from up to 2,000 retained observations
  per chat on first use; missing, unsupported or deleted introductions cannot
  be recovered. Historical user forwards may not be distinguishable in legacy
  observations and are self-claimed only. New forwarded messages are excluded.
- Group context: current speaker, people observed in this same chat, up to 12
  recent messages, lexical retrieval from up to 3,000 observations (30 days),
  up to two recent same-chat media summaries and replies. Date search supports
  yesterday/today/last week, Moscow accounting date. Not semantic/vector search
  and not an unlimited archive. Old raw message retention is unchanged.
- /memory_find ID_ЧАТА | запрос in the owner's private chat searches a single
  explicitly allowed internal group; no public/comment/channel access.
  Durable approved knowledge and task history still use the existing stores.
  No model fine-tuning, no copying Express discussions to STAFF.

## Vision & Voice

- Explicit owner activation /media_on (private), /media_off, /media_chat ID on|off
  for an already enabled internal dialogue chat, /media_status.
  Disabled by default. Inform team about opt-in AI analysis before enabling
  their chats. In groups analyze media only on a direct mention, reply to bot,
  or /vision / direct request in reply to media. No automatic public analysis.
  Existing task proof/receipt routing takes precedence; ask /vision on the
  original photo to inspect it. Images never independently close a task.
- Photo, JPEG/PNG/WebP documents, static stickers; animation/short video/video
  sticker sample up to three JPEG frames with optional ffmpeg installed on VPS.
  No video audio understanding or TGS/Lottie decoding; PDF/office docs deferred.
  8 MiB per file, 30 seconds for video/audio/GIF with reported duration, 20
  attempts per chat/day and 60 globally (UTC). Network/model limits, no redirects
  on download, fixed Telegram file host; do not send token-bearing URLs to API.
- Audio voice messages: Ogg/WAV/MP3/M4A transcription. HJOPS_VOICE_MODEL defaults
  to gpt-4o-mini-transcribe, HJOPS_VISION_MODEL defaults to configured AI model.
  Provider must actually support these endpoints/models. No live API check yet.
  Owner can /voice_apply ID once, within 24h, after inspecting transcript.
  Explicit natural new-task / training statements route only to R1.4 pending
  proposals; other ordinary text goes to private read-only dialogue. Slash
  commands in transcripts are refused, never routed to integrations/update.
  Group voice output is a transcript for human review, not an action.
- Raw media not persisted by agent; temporary decoded frames removed. Redacted
  summaries retained for 7 days in media table (outgoing history has existing
  retention). Requests use configured API; image requests store=False. Do not
  promise provider-side zero retention. Synchronous bounded requests may delay
  polling; this is a pilot with low request limits, not a separate media worker.

## Shift checklist

- No actual club template has been supplied yet. In owner's DM, /checklist_set
  followed by lines stage|text, with stages open, pre, during, close, standard.
  /checklist_confirm N, /checklist_cancel N. Up to 8 per stage, 24 checkable
  items, 8 standards. The active day's snapshot is immutable to template changes.
- /checklist_template, /checklist_status, /checklist_reopen ID (owner).
  Requires R1.4 team activation and R2.2 confirmed tournament day. One board in
  the explicitly configured STAFF (first numeric ID when multiple configured).
  At opening from 14:00 Moscow a board appears; no arbitrary dates.
  Buttons switch section and mark a pending action. Authorized actual shift
  staff or verified manager only. One member's completion counts for both,
  audit actor and timestamp. Standards are not checkboxes. /checklist_issue
  ID | description reports issue privately to owner, no automatic sanctions.
  One aggregate pre-start reminder (last 30 minutes), private snapshot after
  explicit close/last departure, including after midnight. Snapshot is not
  proof of every requirement. Existing perishable checklist remains separate
  until approved final template is provided.
- Board is edited in place, pin best effort, only prior shift pin unpinned
  after successful new pin. Existing task boards are not modified/unpinned.
  Manual Telegram acceptance required, including pin permission and live edits.
  /checklist in STAFF locates the board; no duplicate board.
- Do not infer completion from a photo or model response.

## Acceptance

Run all tests/test_ops_*.py plus compileall and offline demo in branch CI.
Then independently compare both branches at actual current SHA, reconcile
hooks, run combined regression including JACKSIDE tests. Only then publish one
approved SHA to the updater branch. No VPS action during candidate preparation.
