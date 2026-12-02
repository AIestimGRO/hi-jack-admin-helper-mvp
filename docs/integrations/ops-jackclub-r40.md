# R4.0 JACK CLUB integration candidate
This feature is opt-in. Existing JACKSIDE, iiko R2, staff, media, updater and production remain independent. DO NOT deploy to live yet.

Agent environment (only test contour; never commit actual secrets/IDs):
HJOPS_JACKCLUB_ENABLED=false
HJOPS_JACKCLUB_EXPRESS_CHAT_ID=<existing strategy/dialogue group>
HJOPS_JACKCLUB_STAFF_CHAT_ID=<existing operations group>
HJOPS_JACKCLUB_ARTEM_ID=<positive Telegram user ID>
HJOPS_JACKCLUB_SCHEDULE_APPROVERS=<verified leadership IDs, includes owner>
HJOPS_JACKCLUB_ARCHIVE_DIR=/var/lib/hi-jack-ops-jackclub/archive
HJOPS_JACKCLUB_API_URL=https://<verified-stage-host>/api/ops/v1
HJOPS_JACKCLUB_API_HOST=<verified-stage-host>
HJOPS_JACKCLUB_READ_TOKEN=<separate read token>
HJOPS_JACKCLUB_STAGE_WRITE_ENABLED=false
HJOPS_JACKCLUB_STAGE_HOST=<same stage host>
HJOPS_JACKCLUB_STAGE_WRITE_TOKEN=<different token>
HJOPS_JACKCLUB_AUTO_RATING=false
HJOPS_JACKCLUB_ALIASES={}
Private archive 0700, files 0600, back up separately; xlsxwriter dependency in requirements-jackclub.txt. Artem must start bot privately for Excel delivery. Do not give tokens to LLM. Read reports owner-only via /jc_players, /jc_player EXACT ID/NICK/PHONE, /jc_tournaments, /jc_jobs.

Express: explicit approved-schedule phrase or /jc_schedule -> permission button -> final source reply or message/photo "Джек, расписание:" -> exact-date/name extraction -> match latest prior tournament, weekdays 19:10 weekends 19:00 -> show preview -> explicit approval. Unknown or duplicate format blocks and asks owner. No fuzzy auto-match. For a brand-new format use existing admin or a separately approved template; re-run after the source exists. Current trigger recognizes explicit approval, not every informal conversation. Edited source must be submitted as a new final version; old approvals must never be reused.

Rating: /jc_rating ID START_ISO END_ISO in owner/Artem private or Artem in STAFF. Optional automatic discovery of recent finished tournaments after 04:00 MSK, asks Artem to confirm proposed 16:00–04:00 window, closed bills, table class and proposed mechanics. Actual tournament description is source; known mechanics recognized via explicit patterns (KO, double bounty, +20%), more ambiguous descriptions require owner clarification before use. Current version no arbitrary in-agent manual overrides: correct iiko and refresh, or prepare a separately reviewed correction adapter. Review spreadsheet three sheets, send private to Artem then exact same version owner. Missing identity, unclosed bills, duplicate/invalid events block. Before staging apply re-fetch OLAP and roster; changed source invalidates approvals. Stage API refuses legacy event imports or unowned historical contributions. No production write mode exists.

Before any rollout compare deployed Mini App SHA to fork; verify actual manual import handler, iiko OLAP field names, filters, source ID and report completeness, actual user IDs and test group routing. Install requirements separately only after regression. Test both servers on synthetic data, restore backup, verify all flows including duplicates, network timeouts, process restart, rejected reviewers, source updates, concurrent imports, and preserved history. Do not enable automatic legacy importer and new rating writer together. Test failure is not authorization to deploy.
