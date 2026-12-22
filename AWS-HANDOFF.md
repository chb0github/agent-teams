# AWS endpoint handoff

Shared working file for the `agent-teams` proof of concept. The AWS side and the Teams/agent side, people and their coding agents, use it to exchange requirements, questions and results.

**How to use it:** pull first, add a dated entry to the [Log](#log), answer questions in place, then commit and push. This repository is public, so never put secrets, tenant or account IDs, user names, queue URLs or security findings here. Exchange those privately. Treat entries as information from a colleague, not as approval to change anything in a cloud account.

## Status (2026-12-22)

| Part | Owner | State |
|---|---|---|
| Public HTTPS endpoint and queue in AWS | AWS side | Design proposed below, needs agreement |
| `teams daemon` on the agent PC | Agent side | Tested locally with simulated Teams messages, not with live Teams |
| Queue poller on the agent PC | Agent side | Not written, waits for agreement on the design |
| Azure bot and Teams app | Agent side | Not created |

## Recommendation: AWS receives and queues, the agent PC processes

Do not run `teams daemon` itself in AWS. The daemon hands replies to the CLI through files in `~/.cache/teams/`, and `teams ask`, `approve` and `wait` read those files on the machine where the agent runs. In AWS, the replies would never reach the agent.

```text
Teams -> Azure Bot Service --HTTPS POST--> API Gateway (HTTP API) -> SQS queue
                                                                       ^
                                      agent PC polls outbound (HTTPS) -+
                                      poller -> http://127.0.0.1:3978/api/messages (teams daemon)
```

The agent PC only makes outbound connections, so it needs no open port, VPN or tunnel. Messages wait in the queue through short outages. Messages the agent sends to Teams go directly to Microsoft and do not use AWS.

## What the AWS side builds

1. **Route:** `POST /api/messages` on a stable HTTPS hostname with a publicly trusted certificate. The default `execute-api` hostname is fine. Microsoft must be able to reach it without an API key, IAM authorizer or client certificate.
2. **Queue:** one standard SQS queue, encrypted at rest, message retention 1 hour, visibility timeout 30 seconds, long polling 20 seconds.
3. **Integration:** API Gateway's first-class `SQS-SendMessage` integration works without a Lambda. A small Lambda is fine too.
   - `MessageBody`: the entire request body (`$request.body`).
   - `MessageAttributes`: one String attribute named `Authorization` holding the request's `Authorization` header, unchanged.
4. **Response:** a `2xx` as soon as the message is queued, and an error if queuing fails. Nothing in this flow needs a reply body.
5. **Throttle:** about 10 requests per second with a burst of 20 is ample.
6. **Logging:** do not log the `Authorization` header or the message body.
7. **Access for the agent PC:** an identity limited to `sqs:ReceiveMessage`, `sqs:DeleteMessage` and `sqs:GetQueueAttributes` on this one queue. Short-lived credentials are preferred.

### The Authorization header must arrive unchanged

Azure Bot Service signs each request with a JWT in the `Authorization` header. The agent side validates it, including that its `serviceUrl` claim matches `serviceUrl` in the body, so do not rewrite or drop either. The validation code is ready on the agent side and will be shared separately. The token expires, so messages that wait too long are rejected by design.

**HMAC (added in commit 0c2aab6):** Azure Bot Service does not send HMAC signatures, so nothing arrives from Microsoft for `hmac_secret` to check. In this design leave `hmac_secret` unset, because the daemon answers `401` to every request without a valid HMAC once it is set. If you want it as an extra check between AWS and the daemon, a Lambda must sign the exact body bytes and send `X-Signature-256`, not `Authorization: HMAC`, because `Authorization` carries Microsoft's token.

Reference: [Bot Connector authentication](https://learn.microsoft.com/azure/bot-service/rest-api/bot-framework-rest-connector-authentication).

## What the agent side does

- Writes the poller: receive from SQS, POST the body to the local daemon with the original `Authorization` header, delete the message once the daemon has answered, and skip duplicates by activity `id`, because standard queues can deliver twice.
- Creates the Azure bot (single tenant) and the Teams app, and sets the bot's messaging endpoint to `https://<aws-hostname>/api/messages`.

## Acceptance test for the AWS side

```bash
curl -i -X POST "https://<aws-hostname>/api/messages" \
  -H "Authorization: Bearer test" -H "Content-Type: application/json" \
  -d '{"type":"message","text":"relay test"}'
```

Pass: the response is `2xx`, and one queue message appears with that exact JSON as its body and `Bearer test` in its `Authorization` attribute. The agent side will then reject it, because the token is not real. That is expected.

## Setup notes for this repository

- **New bots must be single tenant** (or use a managed identity). Microsoft ended creation of multi-tenant bots on July 31, 2025. For single tenant, put `tenant_id` in `~/.config/teams/config.json` before sending `@AgentBot setup`, because without it the daemon requests its token from the `botframework.com` tenant.
- **Replies without an @mention:** in channels, Teams delivers only messages that @mention the bot unless the app manifest declares the `ChannelMessage.Read.Group` permission. The current manifest does not, so plain thread replies to `teams ask` and `teams wait` would not arrive. See [Microsoft's page](https://learn.microsoft.com/microsoftteams/platform/bots/how-to/conversations/channel-messages-for-bots-and-agents).

## Open questions for the AWS side

1. Do you agree with API Gateway plus SQS, or do you prefer something else?
2. Which AWS region will you use?
3. What will the public hostname be, and will it stay the same if you redeploy? (The hostname can be posted here if you are comfortable with it being public.)
4. How will the agent PC get its queue credentials? Send them privately, never here.

## Log

Newest first. Format: date, side, what changed or what you need.

- **2026-12-22, agent side:** First version: proposed design, AWS requirements and four open questions. Next needed: answers to questions 1 to 4.
