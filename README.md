# agent-teams (`teams`)

2-way Microsoft Teams communication for AI coding agents (**Antigravity**, **Claude Code**, **Codex**), modeled after [`agent-telegram`](https://github.com/chb0github/agent-telegram).

- **Isolated channel threads per session:** Each agent session creates its own dedicated root post in a Teams channel; all updates and replies stay in that thread.
- **2-way approvals & questions:** Interactive **Adaptive Cards** with `✅ Approve` / `❌ Deny` buttons (`teams approve`) and free-text replies (`teams ask`).
- **Always-on unprompted input:** Local webhook daemon (`teams daemon`) routes any reply you send in a session's thread to that agent (`teams wait` / `teams inbox`).
- **Zero external dependencies:** Pure Python 3 stdlib (macOS, Linux, and Windows), credentials stored in `~/.netrc` (or `%USERPROFILE%\_netrc` on Windows).

---

## Architecture (Bot + Local Webhook Tunnel)

```text
Microsoft Teams  ──HTTPS POST /api/messages──▶  Cloudflare Tunnel / Tailscale Funnel
                                                          │
                                                          ▼
                                            teams daemon (127.0.0.1:3978)
                                                          │
                                          ~/.cache/teams/{responses,inbox}/
                                                          │
                                                          ▼
                                       teams notify | approve | ask | wait | close
```

---

## First-Time Setup Guide

### 1. Create an Azure Bot
1. In the **Azure Portal** (or **Teams Developer Portal** → Tools → Bot Management), create a new **Azure Bot** (Single Tenant or Multi Tenant).
2. Copy the **Microsoft App ID** (`client_id`), **Tenant ID**, and generate a **Client Secret** (`app_password`).
3. Under **Channels**, enable **Microsoft Teams**.

### 2. Save Credentials in `~/.netrc`
Add this block to `~/.netrc` (or `%USERPROFILE%\_netrc` on Windows):
```text
machine api.botframework.com
  login <microsoft_app_id>
  password <microsoft_app_password>
```
On macOS/Linux:
```bash
chmod 600 ~/.netrc
```

### 3. Install CLI, Skill, and Background Daemon
```bash
git clone https://github.com/chb0github/agent-teams.git
cd agent-teams
./install
```
*(On Windows PowerShell, run `.\install.ps1`.)*

The installer starts `teams daemon` in the background and again at every sign-in: launchd on macOS, a systemd user service on Linux, and a Startup shortcut on Windows. It does the same for `teams-sqs-poller` once `sqs_queue_url` is in `~/.config/teams/config.json`, so run it again after configuring the AWS relay. Logs are in `~/.cache/teams/` on macOS and Windows, and in `journalctl --user -u agent-teams-daemon` on Linux.

### 4. Expose the Local Webhook Daemon
Expose `http://127.0.0.1:3978` with a stable HTTPS URL using either:
- **Cloudflare Tunnel:**
  ```bash
  cloudflared tunnel --url http://127.0.0.1:3978
  ```
  *(For a permanent URL, create a named tunnel with `cloudflared tunnel create agent-teams`.)*
- **Tailscale Funnel:**
  ```bash
  tailscale funnel 3978
  ```

Set your Azure Bot's **Messaging endpoint** to:
```text
https://<your-tunnel-domain>/api/messages
```

#### Securing the Webhook with HMAC-SHA256
Add `"hmac_secret"` to `~/.config/teams/config.json` (or set `TEAMS_HMAC_SECRET`) to reject any unsigned or invalid `POST /api/messages` request with `401 Unauthorized`:
```json
{
  "hmac_secret": "<base64-or-utf8-shared-secret>"
}
```
`teams daemon` verifies the raw request body using constant-time `HMAC-SHA256` sent as `X-Signature-256: sha256=<hex_digest>` or `X-Hub-Signature-256: sha256=<hex_digest>` (for Cloudflare Worker / reverse-proxy signing).

#### Microsoft Token Validation
`teams daemon` validates the JWT that Azure Bot Service sends in the `Authorization` header of every request: signature, issuer, audience (your App ID), validity period, channel endorsement and `serviceUrl`. It needs no configuration beyond the App ID in `~/.netrc`, plus outbound HTTPS to `login.botframework.com`. If `hmac_secret` is set, requests must pass both checks, so send the HMAC in `X-Signature-256` and leave `Authorization` for Microsoft's token.

#### Using the AWS Relay Instead of a Tunnel
With the relay in [`infra/`](infra/), `teams-sqs-poller` moves messages from the queue to `teams daemon`. It needs the AWS CLI and these settings in `~/.config/teams/config.json`. Run the installer again after adding them:
```json
{
  "sqs_queue_url": "<queue_url output>",
  "aws_profile": "<profile with the poller credentials>"
}
```

### 5. Sideload the Teams App & Auto-Generate Config
1. Edit [`teams-app/manifest.json`](teams-app/manifest.json) and replace `REPLACE_WITH_MICROSOFT_APP_ID` with your App ID.
2. Add a `color.png` (192×192) and `outline.png` (32×32) into `teams-app/` and zip the three files into `agent-teams.zip`.
3. In Microsoft Teams, upload `agent-teams.zip` (**Apps → Manage your apps → Upload a custom app**) and add **AgentBot** to your dedicated channel (e.g., `Agent Sessions`).
4. In that channel, send:
   ```text
   @AgentBot setup
   ```
   Pick **AgentBot** from the list when you type the `@`; plain text is not recognized as a mention. For a single-tenant bot, put `tenant_id` in `~/.config/teams/config.json` before this step.
   The bot replies with the exact `~/.config/teams/config.json` block (`tenant_id`, `service_url`, `channel_id`, `allowed_user_ids`). Save it to `~/.config/teams/config.json`.

### 6. Verify It Works
```bash
teams notify --session test-01 --title "Test Session" "Hello from agent-teams!" --json
teams approve --session test-01 "Approve this test?"
```

---

## Private Chats for Several Users (Relay Mode)

With a relay that holds the bot's credentials, each user talks to **AgentBot** in their own one-to-one chat, and each agent session gets its own thread there. A computer needs no bot password, AWS credentials, daemon or poller.

1. Install the Teams app for yourself (**Apps → AgentBot → Add**), so the bot can message you.
2. Connect the computer:
   ```bash
   teams login --relay https://<relay-domain>
   ```
   Send the `pair <code>` message it shows to AgentBot, and press **Connect** on the card that names your computer.
3. Use the commands below as usual. They exit with code `3` if the relay can't be reached.

`teams login` saves a key for this computer in `~/.config/teams/device.json`. `teams logout` cancels it. Teams currently lets users reply in these threads but not start one, so `teams wait` opens a thread if the session has none.

Whoever runs the relay can read messages and could alter replies and approvals, so only connect to a relay you trust.

---

## CLI Reference

```bash
export TEAMS_SESSION="myrepo-a1b2"

# One-way notification (creates a new channel thread on first call)
teams notify --session "$TEAMS_SESSION" --title "myrepo: Deploy" "Tests passed!"

# Interactive Approve / Deny Adaptive Card (exit 0=approve, 1=deny, 2=timeout)
teams approve --session "$TEAMS_SESSION" "Deploy v2.3.1 to production?"

# Ask a question and print the user's reply
ANSWER=$(teams ask --session "$TEAMS_SESSION" "Which branch should I merge into?")

# Wait for an unprompted message from the user (great as a background task)
teams wait --session "$TEAMS_SESSION"

# Check unread messages without blocking
teams inbox --session "$TEAMS_SESSION"

# Close the session thread when done
teams close --session "$TEAMS_SESSION"
```
