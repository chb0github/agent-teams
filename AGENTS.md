# AGENTS.md — `agent-teams` (`teams`)

Instructions for AI coding agents installing or using `agent-teams`.

## Onboarding Steps
1. **Install CLI & skill:**
   - **macOS / Linux:** `git clone https://github.com/chb0github/agent-teams.git ~/agent-teams && cd ~/agent-teams && ./install`
   - **Windows (PowerShell):** `git clone https://github.com/chb0github/agent-teams.git "$env:USERPROFILE\agent-teams"; cd "$env:USERPROFILE\agent-teams"; .\install.ps1`
2. **Verify credentials (never print or log the App Password):**
   - Check `~/.netrc` (macOS/Linux) or `%USERPROFILE%\_netrc` (Windows) for `machine api.botframework.com`.
   - If missing, ask the user for their Azure Bot `microsoft_app_id` and `microsoft_app_password` and write the entry (`chmod 600 ~/.netrc` on POSIX).
3. **Verify channel config:**
   - Check `~/.config/teams/config.json` for `tenant_id`, `service_url`, `channel_id`, and `allowed_user_ids`.
   - If missing, start `teams daemon`, expose it via Cloudflare Tunnel / Tailscale Funnel, and have the user send `@AgentBot setup` in their Teams channel to generate the config automatically.
4. **Follow `SKILL.md`:**
   - Open an isolated channel thread with a unique `--session <machine-or-repo>-<4-char-id>` and `--title` via `teams notify`.
   - Arm `teams wait --session <id>` in the background and re-arm after each incoming message.
   - Send a final summary and run `teams close --session <id>` when finished.
