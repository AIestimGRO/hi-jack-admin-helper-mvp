# Combined OPS R3.1B/R3.1C + Intelligence

Parents: R3.1C 5a3500a8535a95081779b7c60bdd9e18fedf1d60; Intelligence 65316a6b6d342e4bf81a6543d29a199489206072. Common base R2.2 054fadd.

Only core.py, bot.py and workflow require combined glue. All JACKSIDE files, including read-only reconciliation probe, retain their source blobs. Existing R3.1B settings, tunnel, cache, timer and credentials remain unchanged. R3.1C source is included without adding a schedule or enabling reconciliation automatically. No JACKSIDE server or iiko changes.

Run full OPS regression and offline demo. Before deploying check actual live checkout: R3.1B may have been deployed as detached HEAD. Existing updater requires the named working branch. Reattach that branch to the exact deployed commit only after verifying a clean checkout, branch ancestry and expected local ref. Do not downgrade to R2.2 to reattach. Then /update and confirm exact combined SHA. Keep service settings and secrets unchanged.

After deployment: verify /jackside, /iiko, /people, /media_status and /checklist_template. Media remains opt-in; actual vision/transcription and ffmpeg support need live checks. Shift template still requires owner's actual checklist and approval; tournament reminders currently use confirmed dates in R2.2.
