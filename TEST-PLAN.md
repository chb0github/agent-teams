# Test Plan — `agent-teams`

End-to-end verification plan for the Microsoft Teams 2-way agent communication stack (`Teams -> Azure Bot Service -> AWS API Gateway -> SQS -> Local Poller -> teams daemon -> teams CLI`).

---

## 1. AWS Relay Layer (Independent Verification)

### 1.1 Relay Acceptance Test
Send a simulated webhook request to the live API Gateway endpoint:
```bash
curl -i -X POST "https://<aws-hostname>/api/messages" \
  -H "Authorization: Bearer test" \
  -H "Content-Type: application/json" \
  -d '{"type":"message","text":"relay test"}'
```
- **Pass criteria:**
  - HTTP response is `200 OK` immediately.
  - One message appears in SQS with exact `Body` = `{"type":"message","text":"relay test"}` and `MessageAttributes.Authorization.StringValue` = `"Bearer test"`.
  - Message is cleanly deleted by the poller after processing.

### 1.2 Scoped IAM Permissions
Using the `agent-teams-poller` credentials:
- `sqs:ReceiveMessage`, `sqs:DeleteMessage`, `sqs:GetQueueAttributes` on `agent-teams-inbox` → **succeed**.
- `sqs:SendMessage` or access to any other AWS resource → **AccessDenied**.

### 1.3 Security & No-Logging Check
- Verify CloudWatch Logs has no log group/entries containing `Authorization` headers or message bodies from `agent-teams-relay`.

---

## 2. Message Authentication & Deduplication

### 2.1 Invalid / Expired JWT Rejection
- Forward the `Bearer test` message from Test 1.1 through the poller to `teams daemon`.
- **Pass criteria:** `teams daemon` rejects it with `401 Unauthorized` (does not write to `~/.cache/teams/inbox/` or `responses/`).

### 2.2 Duplicate Delivery Deduplication
- Deliver the same Teams activity `id` twice to the poller / daemon.
- **Pass criteria:** Only one entry is written to `~/.cache/teams/inbox/` and `teams wait` / `teams ask` only receives it once.

---

## 3. Per-Session Topic Isolation (Telegram Forum Topic Parity)

Run two concurrent sessions (`sess-a` and `sess-b`) against the same Teams channel:

### 3.1 Independent Thread Creation (`notify`)
```bash
teams notify --session sess-a --title "Session A: API" "Started Session A" --json
teams notify --session sess-b --title "Session B: UI"  "Started Session B" --json
```
- **Pass criteria:**
  - Two **separate** root posts appear in the Teams channel (`Session A: API` and `Session B: UI`).
  - Both return distinct `conversation_id` values (`...;messageid=<idA>` vs `...;messageid=<idB>`).
  - A second `teams notify --session sess-a "Update A2"` posts as a **reply inside Thread A**, not as a new root post and not in Thread B.

### 3.2 Isolated Free-Text Routing (`ask` & `wait`)
In two terminals concurrently:
```bash
# Terminal 1
teams ask --session sess-a "Which branch for A?" --timeout 120
# Terminal 2
teams ask --session sess-b "Which branch for B?" --timeout 120
```
- User replies `"main-b"` in **Thread B** first, then `"main-a"` in **Thread A**.
- **Pass criteria:**
  - Terminal 2 exits `0` and prints `main-b` immediately while Terminal 1 remains blocked.
  - Terminal 1 exits `0` and prints `main-a` only after the user replies in Thread A.
  - No cross-talk between `sess-a` and `sess-b` inboxes.

### 3.3 Isolated Interactive Approvals (`approve`)
In two terminals concurrently:
```bash
# Terminal 1
teams approve --session sess-a "Deploy Service A?" --timeout 120
# Terminal 2
teams approve --session sess-b "Deploy Service B?" --timeout 120
```
- User clicks **✅ Approve** on Card A and **❌ Deny** on Card B.
- **Pass criteria:**
  - Terminal 1 prints `approve` and exits `0`; Card A updates in place to `✅ Approved` (buttons removed).
  - Terminal 2 prints `deny` and exits `1`; Card B updates in place to `❌ Denied` (buttons removed).
  - Neither button click affects the other session.

### 3.4 Unprompted Background Wakeup (`wait`)
- Arm `teams wait --session sess-a` and `teams wait --session sess-b` in the background.
- User sends an unprompted reply `"pause and check logs"` in Thread A (without `@mention` once `ChannelMessage.Read.Group` is enabled).
- **Pass criteria:** Only `sess-a`'s `teams wait` exits `0` with `"pause and check logs"`; `sess-b`'s `teams wait` stays armed.

### 3.5 Clean Teardown (`close`)
```bash
teams close --session sess-a
```
- **Pass criteria:**
  - Closing notice posts in Thread A and `sess-a` is removed from `~/.cache/teams/topics.json`.
  - `sess-b` continues working unaffected.
