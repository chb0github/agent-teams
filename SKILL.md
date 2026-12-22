---
name: teams
description: >-
  2-way Microsoft Teams communication with the user when they are away. Use the local
  `teams` CLI (backed by ~/.netrc and a Teams Bot webhook daemon) for notifications,
  interactive Approve/Deny Adaptive Cards, and free-text questions. Each agent session
  gets its own isolated channel thread in Microsoft Teams.
---

# Microsoft Teams 2-Way Agent Communication (`teams`)

Use the `teams` CLI (`~/.local/bin/teams`) to communicate with the user over Microsoft Teams from any agent or session. Each session automatically gets its own isolated **channel thread** in the user's Teams channel, and multiple concurrent sessions can wait on approvals/questions safely without colliding.

If this computer was connected with `teams login`, messages go to the user's private chat with the bot instead, one thread per session. The commands are the same, and no daemon is needed. Exit code `3` means the relay couldn't be reached: it is not an answer from the user.

## Session Isolation

Always pass a unique `--session` (e.g., your conversation ID or `<repo>-<short_id>`) and optional `--title` so your session has its own dedicated channel thread:

```bash
export TEAMS_SESSION="myrepo-a1b2"
```

## Commands

### 1. Send a one-way notification
```bash
teams notify --session "$TEAMS_SESSION" --title "myrepo: Build" "Build finished and all 42 tests passed."
```

### 2. Request 2-way Approve / Deny confirmation
Sends an Adaptive Card with **✅ Approve** and **❌ Deny** buttons in the session's thread and waits for the user's click:
```bash
teams approve --session "$TEAMS_SESSION" "Deploy v2.3.1 to production?" --timeout 300
```
- **Exit code `0`** (`approve`): Approved
- **Exit code `1`** (`deny`): Denied
- **Exit code `2`** (`timeout`): No response within timeout

### 3. Ask a free-text question
Posts a question in the session's thread and prints the user's reply to stdout:
```bash
ANSWER=$(teams ask --session "$TEAMS_SESSION" "Which branch should I merge into?" --timeout 300)
```
- **Exit code `0`**: Prints the user's reply
- **Exit code `2`**: Timed out

### 4. Always listen for unprompted messages from the user
The background `teams daemon` continuously receives replies and Adaptive Card clicks from Teams into `~/.cache/teams/inbox/`.
- **Keep a background listener armed** whenever a session has an active Teams thread:
  ```bash
  teams wait --session "$TEAMS_SESSION"
  ```
  Run this as a background task so you are automatically woken up when the user replies in Teams—and **re-arm `teams wait`** after handling each message.
- **Check unread messages (non-blocking):**
  ```bash
  teams inbox --session "$TEAMS_SESSION"
  ```

### 5. Send a final message and close the thread when the session ends
```bash
teams notify --session "$TEAMS_SESSION" "Session complete: <brief summary of what was done>."
teams close --session "$TEAMS_SESSION"
```

## Guidelines
- Keep messages concise with key context (action, repo/target).
- Use `--session` (or `TEAMS_SESSION`) consistently throughout a session so all messages stay in one isolated thread.
- Never print or log the Bot App Password from `~/.netrc`.
