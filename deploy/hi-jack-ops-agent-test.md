# VPS staging rollout — `@HJackAI_bot`

**Do not run these commands against the active app directory.** The installed
Admin Helper/JACKSIDE services and databases are not touched by this pilot.
The commands below are a manual runbook for the club's administrator with
normal `sudo` access, not an automatic production deployment.

## 1. Stage the branch in a distinct directory

Confirm `/opt/hi-jack-ops-agent-test` does not already contain important work.
If it exists, inspect it and stop; do not overwrite or delete it.

```bash
sudo useradd --system --home-dir /var/lib/hi-jack-ops-agent-test --shell /usr/sbin/nologin hjops
sudo install -d -o hjops -g hjops -m 700 /var/lib/hi-jack-ops-agent-test
sudo git clone --single-branch --branch feature/hj-ops-agent-pilot-20261201 \
  https://github.com/AIestimGRO/hi-jack-admin-helper-mvp.git /opt/hi-jack-ops-agent-test
cd /opt/hi-jack-ops-agent-test
sudo python3 -m venv .venv
sudo .venv/bin/python -m pip install --upgrade pip
sudo .venv/bin/python -m pip install openai
sudo .venv/bin/python -m unittest discover -s tests -p test_ops_agent_pilot.py -v
```

The `openai` package is optional and can be omitted until AI classification
is approved. The core pilot works with the Python standard library alone.

## 2. Configure server-local secrets (no credentials in Git/ChatGPT)

Create `/etc/hi-jack-ops-agent-test.env` from the harmless keys in
`ops_agent/env.example`, set `HJOPS_TELEGRAM_BOT_TOKEN` from BotFather and
`HJOPS_EXPECTED_BOT_USERNAME=HJackAI_bot`. Keep sending and AI disabled.
Initially use only the **test** group for `HJOPS_OPERATIONS_CHAT_IDS`.

Set `HJOPS_DATABASE_PATH=/var/lib/hi-jack-ops-agent-test/ops.sqlite`.
Only root should be able to read the environment file:

```bash
sudo chown root:root /etc/hi-jack-ops-agent-test.env
sudo chmod 600 /etc/hi-jack-ops-agent-test.env
```

Use the admin's usual privileged secret-entry method to create that file.
Do not paste tokens into a GitHub issue, PR, terminal transcript or this chat.

## 3. Discover chat and owner IDs before starting the service

Send a message to `@HJackAI_bot` privately, add it to the isolated test group,
and mention it there. Run the discovery command in a root shell after loading
the environment file. It prints **only numeric IDs**, never Telegram text:

```bash
cd /opt/hi-jack-ops-agent-test
sudo bash -c 'set -a; source /etc/hi-jack-ops-agent-test.env; set +a; .venv/bin/python -m ops_agent.bot --discover-ids'
```

Enter the discovered private user ID and test group ID into the environment
file. Do not include the existing staff, dealer or strategic chats yet.

## 4. Start a strictly isolated read-only systemd service

Before enabling, ensure the dedicated path/user/database/environment file are
configured. Then:

```bash
sudo cp deploy/systemd/hi-jack-ops-agent-test.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hi-jack-ops-agent-test.service
sudo systemctl status hi-jack-ops-agent-test.service --no-pager
sudo journalctl -u hi-jack-ops-agent-test.service -n 60 --no-pager
```

With `HJOPS_SENDING_ENABLED=false`, the bot receives and records allowed
messages but **sends nothing**. Check the test database for expected work items.
Only after explicit acceptance set `HJOPS_SENDING_ENABLED=true` and restart
**this** service. `/digest` then works in the owner's private bot chat.

## 5. Safeguards and rollback

- This poller must use the dedicated `@HJackAI_bot` token. The code checks
  identity through `getMe` and rejects other bot credentials.
- Never remove an existing webhook or stop the active `hi-jack-admin-helper`,
  `JACKSIDE` or tournament timer service.
- There is no port, Nginx route, or web endpoint for this pilot.
- Restrict filesystem access to the bot database and backups. Determine data
  retention before connecting real employee chats.
- Stop only the new service if anything is wrong:

```bash
sudo systemctl stop hi-jack-ops-agent-test.service
```

The new source directory and SQLite database can be left intact for inspection;
this rollback does not require deleting anything or restoring club data.
