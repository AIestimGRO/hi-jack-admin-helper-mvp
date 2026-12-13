# JACK CONTROL — private owner Mini App

## Purpose
Separate owner interface for @HJackAI_bot. The player Mini App remains untouched.
JACK remains the single execution engine: this application reads existing data,
submits missions and answers, and uses the existing delivered-card approval
receipt and revision. It never directly publishes a rating, creates a tournament,
orders goods or pays a supplier.

## Implemented
- Responsive Russian interface: home, inbox, mission history, persistent
  composer, tournament creation form, stock search and expanded duplicate
  balances, teams, tasks, ratings, supplier policies, reports, finance,
  JackSide, approved rules, local health, reserved LIVE module.
- Authenticated API: Telegram initData HMAC, exact owner ID, expiry,
  duplicate query-field rejection, explicit HTTPS origin and no CORS.
- Agent mission admission with a namespaced idempotency key and string IDs.
- Decisions use the original delivered card, exact revision and receipt
  binding, existing MissionDesk.decide and unchanged business authorization.
- Replies to an outstanding question reference its actual delivered message.
- On-demand iiko refresh uses the existing credentialed scheduler.
- Real data is returned only after server-side authentication. Explicit
  preview mode shows synthetic data and does not send mutations to production.
- No client credentials, bot token, supplier account or player database dump.

## Still to connect / improve
- Private HTTPS route and owner-specific Telegram menu. No deployment
  authorization is obtained by creating this feature branch.
- Full coverage of legacy native command-specific operations; current app
  submits agent missions rather than imitating Telegram polling updates.
- Report documents (Excel/PDF), real tournament media, detailed rating review
  and role-specific legacy approvals need dedicated owner-protected adapters.
- Read-only supply forecast is exposed to JACK Agent Core through `supply_plan`, reusing the deterministic JACK CONTROL calculation. It is a forecast, not an order; no supplier submission or payment is connected. Rioba: ask during the first actual METRO order of a calendar month; no standalone reminder; add only on owner request.
- Future broadcasting adapter: inspect the existing club broadcast app and
  OBS integration first. Start with read-only health and preview, then
  explicit scene and start/stop actions through a scoped authenticated bridge.
  Do not expose OBS WebSocket or RTMP secrets to the public internet.

## Staging and deployment
1. Run isolated acceptance workflow and check actual results. Use the existing
   feature branch and a synthetic database for preview. Do not copy production
   credentials to preview hosting.
2. Review and fast-forward only after checking the integration branch head.
3. Deploy a separate opt-in WSGI process on loopback, with a production WSGI
   host and timeouts, using a root-managed service and dedicated restricted
   environment (not a public Python development server). Preserve the
   existing bot, owner, rating and agent worker services.
4. Configure an HTTPS route on an owner-approved host. Proxy only this app,
   preserve the original Origin header, limit request sizes, set timeouts and
   prevent logs from recording Authorization or request bodies. No external
   public access to SQLite or the loopback port.
5. The deployment environment must match the current agent policy and model
   flags and include read-only Mini App access as needed. The bot token stays
   server-side. Do not copy iiko, supplier, production rating or schedule
   write tokens into frontend assets or log them. Enable HJOPS_CONTROL_ENABLED
   only after service configuration and verify the configured HJOPS_CONTROL_ORIGIN.
6. Verify static assets over HTTPS, reject missing/forged/non-owner auth,
   verify an owner-signed read through Telegram, then test one nonmutating
   mission, one stale/duplicate approval and one iiko refresh. Verify existing
   services remain healthy. Never publish a test tournament/rating or send
   a test supplier order without explicit owner approval.
7. Register a Web App menu button for the owner chat only via Bot API
   setChatMenuButton (not a global menu). Confirm it opens the right HTTPS
   route and that non-owner sessions remain forbidden.

## Local preview
Serve ops_agent/control_web with a local static server and open
/index.html?preview=1 (or open index.html as a local file). Demo mode is
explicit and uses synthetic data. It is not a live club session.

## CI
Dedicated workflow checks JavaScript syntax, Mini App authentication and
receipt handling, existing mission contracts, and full OPS and JACK CLUB
regression. See workflow run evidence rather than treating source edits as
a production deployment.

Official auth reference: https://core.telegram.org/bots/webapps
