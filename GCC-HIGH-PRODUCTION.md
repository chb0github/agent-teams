# `agent-teams` — PoC Learnings & GCC High Enterprise Productionization Guide

This document captures everything learned during the December 2026 commercial proof of concept (`chb0github/agent-teams`) and provides a deep-dive blueprint for productionalizing `agent-teams` in an **Enterprise Microsoft 365 GCC High** tenant (FedRAMP High / CMMC 2.0 / ITAR / DFARS 252.204-7012).

---

## Part 1: What We Learned in the PoC

### Verified End-to-End Architecture
```text
Developer Laptop (macOS / Linux / Windows)
  └─ teams CLI (no daemon, no poller, no AWS creds, no bot password)
       │  HTTPS + Bearer <revocable device_key>
       ▼
AWS Relay (API Gateway HTTP API + Lambda + DynamoDB + SSM SecureString)
       │  Bot Framework REST API (OAuth2 client_credentials, single-tenant)
       ▼
Azure Bot Service ──▶ Microsoft Teams (Private 1:1 Chat with AgentBot)
```

### Key Technical Findings & Gotchas Solved
1. **Single-tenant bots only:** Microsoft ended creation of multi-tenant Azure Bots on July 31, 2025. Single-tenant bots MUST request OAuth tokens from `https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token` (not `botframework.com`).
2. **Teams App Manifest v1.25:** Teams rejected schema v1.16. Schema `1.25` requires `supportsChannelFeatures: "tier1"`, removes `packageName`, and (for channel mode) declares RSC permission `ChannelMessage.Read.Group` so replies arrive without `@mention`.
3. **1:1 Personal Chat Threads (`replyChains`):**
   - `POST /v3/conversations/{a:...}/activities` creates a top-level root message and returns `rootId`.
   - `POST /v3/conversations/{a:...}/replyChains/{rootId}` posts text and Adaptive Cards inside that thread.
   - Incoming user replies and Adaptive Card button clicks carry `channelData.replyChain.id == rootId` (while `conversation.id` is identical across all threads in the 1:1 chat).
   - **Collision gotcha:** Teams message IDs are millisecond timestamps, so the relay's thread routing key MUST be scoped by conversation: `ROOT#<conv_id>#<root_id>`, never `ROOT#<root_id>`.
   - **Card updates:** `PUT /v3/conversations/{conv_id}/activities/{replyToId}` updates Adaptive Cards in place inside a `replyChains` thread (removes buttons and shows `✅ Approved` / `❌ Denied`).
   - **First-press idempotency:** Guard button presses with a conditional write (`attribute_not_exists(pk)`) so duplicate clicks or retries never trigger twice.
4. **Bot Connector JWT Validation:**
   - Pure Python stdlib RSASSA-PKCS1-v1_5 + SHA-256 verification against Microsoft's JWKS (`login.botframework.com/v1/.well-known/openidconfiguration`), checking `alg == RS256`, `iss`, `aud == app_id`, `nbf`/`exp` (±5m skew), `serviceUrl` match, `channelId in endorsements`, and `tenant_id`.
   - **Trust boundary insight:** Microsoft's JWT is **not** bound to the HTTP request body and expires quickly. Therefore, the relay itself is inside the trust boundary and must validate the JWT at ingress.
5. **Zero-daemon CLI UX:**
   - `teams login --relay <url>` generates an 8-character single-use pairing code; the user types `pair <code>` in their 1:1 `AgentBot` chat and clicks **Connect** on an Adaptive Card naming the computer.
   - `teams notify`, `ask`, `approve`, `wait`, `close` talk directly to the relay over HTTPS (`GET /poll?wait=20&session_id=...`), eliminating local daemons, SQS pollers, tunnels, and AWS credentials on developer laptops.
6. **Secret hygiene:**
   - Bot credentials were transferred via RSA-4096 OAEP (SHA-256), decrypted in memory only, and written directly to AWS SSM Parameter Store (`SecureString`, outside Terraform state).
   - Device keys are stored hashed (SHA-256) in DynamoDB and revocable via `DELETE /device` (`teams logout`).
   - Lambda execution role has **no CloudWatch Logs permissions** in the PoC to prevent accidental logging of tokens or message bodies.

---

## Part 2: Productionalizing for an Enterprise Tenant in GCC High

### 1. Sovereign Cloud Boundary (Non-Negotiable)
**Do NOT host the relay in commercial AWS (`us-east-1`) or commercial Azure for a GCC High tenant.**
- Sending GCC High Teams messages (which may contain CUI, ITAR technical data, or internal repo/deployment details) to a commercial cloud endpoint violates **FedRAMP High**, **DFARS 252.204-7012**, and **CMMC 2.0**.
- **Recommended hosting (Option A — Best):** **Azure Government** (`usgovvirginia` / `usgovtexas`), inside the same sovereign boundary as M365 GCC High.
  - Native **User-Assigned Managed Identity** for the Azure Bot → **zero client secrets / zero bot passwords to store or rotate**.
  - Native Entra ID (Azure Gov) integration and Azure Monitor / Sentinel audit logging.
- **Alternative hosting (Option B):** **AWS GovCloud (US)** (`us-gov-west-1` / `us-gov-east-1`) if the enterprise already standardizes on AWS GovCloud.
  - Same Terraform stack (`infra/`) with `aws_region = "us-gov-west-1"`, KMS-encrypted DynamoDB + SSM/Secrets Manager, and FedRAMP High API Gateway.

---

### 2. Required Sovereign Endpoint Changes (GCC High / Azure Government)
Every hardcoded commercial Microsoft URL in `infra/relay.py` must be parameterized by cloud environment (`commercial` vs `gcchigh`):

| Setting | Commercial (PoC) | GCC High / Azure Government |
| :--- | :--- | :--- |
| **Entra ID Token URL** | `https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token` | `https://login.microsoftonline.us/{tenant}/oauth2/v2.0/token` |
| **Bot OAuth Scope** | `https://api.botframework.com/.default` | `https://api.botframework.us/.default` *(verify in Azure Gov Bot blade)* |
| **OpenID Config URL** | `https://login.botframework.com/v1/.well-known/openidconfiguration` | `https://login.botframework.us/v1/.well-known/openidconfiguration` |
| **Expected JWT `iss`** | `https://api.botframework.com` | `https://api.botframework.us` |
| **Allowed `serviceUrl`** | `*.trafficmanager.net` / `*.teams.microsoft.com` | Strictly allowlist `*.gov.teams.microsoft.us` (e.g., `https://smba.infra.gov.teams.microsoft.us/amer/`) |

> **Security hardening:** Add an explicit `serviceUrl` host allowlist check in `verify_bot_jwt()` so a compromised or unexpected `serviceUrl` can never cause SSRF from the relay Lambda/Function.

---

### 3. GCC High Feature Parity Warning: `replyChains` in 1:1 Chats
- Threaded replies in 1:1 personal bot chats (`POST /v3/conversations/{id}/replyChains/{rootId}`) are a **Microsoft preview feature** in Commercial.
- **GCC High typically lags Commercial by 6–18 months** on preview Teams features.
- **Action before rollout:** Run the `replyChains` smoke test in GCC High first.
  - **If `replyChains` is supported:** Use the exact 1:1 private chat flow as built.
  - **If `replyChains` is NOT yet supported in GCC High:** Keep the exact same relay/device-key architecture, but back each user with a **private 1-person Team channel** (or fall back to flat 1:1 chat with `replyToId` quoting) until Microsoft rolls `replyChains` out to GCC High.

---

### 4. Enterprise Identity, Access Control & Offboarding
1. **Entra ID Group Gating:** Restrict pairing (`pair <code>`) and `/send` to members of an approved Entra ID Security Group (e.g., `SG-AgentTeams-Users`) — either via a Graph API check during pairing or an Entra ID App Role assignment on the Enterprise Application.
2. **Eliminate Long-Lived Device Keys (or Enforce Rotation):**
   - Add a **key TTL** (e.g., 30 or 90 days) with automatic refresh or re-pair.
   - Add an **admin revocation endpoint / CLI** (`DELETE /admin/users/{aad_id}/devices`) hooked into employee offboarding (Entra ID Lifecycle Workflows) so departing users' devices are revoked immediately.
3. **Conditional Access & Managed Devices:** If developer workstations are Intune/MDM-managed, optionally require mTLS client certificates or corporate VPN/egress IP allowlisting on `/pair/*`, `/send`, `/poll`, `/ack`, `/close`.

---

### 5. App Distribution & Teams Governance
- **No sideloading in production:** Upload the Teams app package (`manifest.json` + icons) to the **Teams Admin Center → Org-Wide App Catalog** (`Manage apps → Upload new app`).
- **Scoped rollout:** Use a **Teams App Permission Policy** to expose `AgentBot` only to the engineering/developer security group.
- **App Setup Policy (optional):** Auto-install `AgentBot` for authorized developers so they never hit `403 Bot is not installed in user's personal scope`.

---

### 6. Security, Compliance & Audit Logging (NIST 800-171 / CMMC)
1. **Metadata-only Audit Logs (AU-2 / AU-3):**
   - Unlike the PoC (which disabled CloudWatch Logs completely), enterprise production requires **audit logs** shipped to SIEM (Microsoft Sentinel / Splunk).
   - Log **structured metadata only**: `timestamp`, `request_id`, `route`, `aad_object_id`, `device_id`, `session_id`, `action` (`pair_start`, `pair_approved`, `send`, `decision`, `close`, `revoke`), `http_status`.
   - **Never log** `text`, `prompt`, `Authorization`, `device_key`, `code`, or `pair_token`.
2. **Encryption & Key Management (SC-28 / SC-12):**
   - Customer-managed KMS keys (CMK) for DynamoDB / Cosmos DB and Secrets Manager (if on AWS GovCloud).
   - TLS 1.2+ / 1.3 enforced on all custom domains (`agent-teams.internal.company.com`).
   - Short TTL on message payloads in the relay store (e.g., 1–24 hours, deleted immediately on `/ack`).
3. **WAF & Rate Limiting:**
   - Put **Azure Front Door WAF** or **AWS WAF** in front of the public `/api/messages` endpoint.
   - Rate-limit `/pair/start` per IP (e.g., 5/min) to prevent pairing-code table flooding.
4. **Data Classification / CUI Policy:**
   - Update `SKILL.md` with an explicit rule reminding agents **not** to include raw secrets, CUI, or export-controlled source code in Teams notifications/approval prompts — summarize actions only (e.g., *"Approve Terraform apply for staging-vpc?"*).

---

### 7. Operational Readiness & IaC
- **Remote Terraform State:** Move `terraform.tfstate` out of local disk into encrypted **AWS GovCloud S3 + DynamoDB lock** (or **Azure Gov Storage Account** with RBAC + soft delete).
- **CI/CD & Automated Tests:** Commit the unit test suites (JWT validation, relay routing, client retries) into `tests/` and run them on every PR via GitHub Actions.
- **Custom Domain:** Use a stable corporate domain (`https://agent-teams.<corp-domain>/api/messages`) backed by ACM / Azure Key Vault certs so the Azure Bot Messaging Endpoint never changes across stack rebuilds.
- **Legacy Cleanup:** Once all users are on the 1:1 relay, remove the legacy SQS queue (`agent-teams-inbox`), `agent-teams-poller` IAM user/key, and rotate the PoC bot password.
