"""agent-teams AWS relay Lambda.

Handles:
- POST /api/messages  (Azure Bot Service webhook: personal 1:1 chat routed via DynamoDB;
                       non-personal channel messages forwarded to legacy SQS queue)
- POST /pair/start    (start device pairing, returns 8-char code + pair_token)
- POST /pair/finish   (poll/finish pairing: 202 waiting, 403 cancelled, 410 expired, 200 {device_key, user_name})
- POST /send          (send text or approval card to user's 1:1 chat thread)
- GET  /poll          (long-poll up to 20s for unacked messages, optional ?session_id=...)
- POST /ack           (acknowledge and delete messages by id)
- POST /close         (close a session thread)
- DELETE /device      (revoke caller's device key)
"""

import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import boto3
from boto3.dynamodb.conditions import Key

sqs = boto3.client("sqs")
ssm = boto3.client("ssm")
ddb = boto3.resource("dynamodb")

QUEUE_URL = os.environ["QUEUE_URL"]
TABLE_NAME = os.environ["TABLE_NAME"]
BOT_CREDS_PARAM = os.environ["BOT_CREDS_PARAM"]
table = ddb.Table(TABLE_NAME)

OPENID_CONFIG_URL = "https://login.botframework.com/v1/.well-known/openidconfiguration"
BOT_ISSUER = "https://api.botframework.com"
KEYS_MAX_AGE = 24 * 3600
KEYS_MIN_REFRESH = 300
CLOCK_SKEW = 300
MAX_BODY = 1024 * 1024
SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")

_keys_cache = {"keys": {}, "fetched_at": 0.0, "tried_at": 0.0}
_creds_cache = {"data": None, "fetched_at": 0.0}
_token_cache = {"access_token": None, "expires_at": 0.0}


def json_resp(status: int, body: dict | None = None) -> dict:
    if body is None:
        return {"statusCode": status, "body": ""}
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def get_bot_creds() -> dict:
    now = time.time()
    if _creds_cache["data"] and now - _creds_cache["fetched_at"] < 300:
        return _creds_cache["data"]
    res = ssm.get_parameter(Name=BOT_CREDS_PARAM, WithDecryption=True)
    data = json.loads(res["Parameter"]["Value"])
    _creds_cache["data"] = data
    _creds_cache["fetched_at"] = now
    return data


def get_bot_token(creds: dict) -> str:
    now = time.time()
    if _token_cache["access_token"] and _token_cache["expires_at"] > now + 120:
        return _token_cache["access_token"]
    token_url = f"https://login.microsoftonline.com/{creds['tenant_id']}/oauth2/v2.0/token"
    form = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "client_id": creds["microsoft_app_id"],
        "client_secret": creds["microsoft_app_password"],
        "scope": "https://api.botframework.com/.default",
    }).encode("utf-8")
    req = urllib.request.Request(
        token_url,
        data=form,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    _token_cache["access_token"] = body["access_token"]
    _token_cache["expires_at"] = now + int(body.get("expires_in", 3600))
    return _token_cache["access_token"]


def bf_request(creds: dict, service_url: str, method: str, path: str, payload: dict | None = None) -> dict:
    url = f"{service_url.rstrip('/')}{path}"
    token = get_bot_token(creds)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Authorization": f"Bearer {token}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read().decode("utf-8").strip()
        return json.loads(raw) if raw else {}


def b64url_decode(s: str) -> bytes:
    return base64.b64decode(s + "=" * (-len(s) % 4), altchars=b"-_", validate=True)


def fetch_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_signing_key(kid: str) -> dict | None:
    now = time.time()
    stale = now - _keys_cache["fetched_at"] > KEYS_MAX_AGE
    if (stale or kid not in _keys_cache["keys"]) and now - _keys_cache["tried_at"] > KEYS_MIN_REFRESH:
        _keys_cache["tried_at"] = now
        try:
            jwks = fetch_json(fetch_json(OPENID_CONFIG_URL)["jwks_uri"])
            _keys_cache["keys"] = {k["kid"]: k for k in jwks["keys"] if k.get("kty") == "RSA"}
            _keys_cache["fetched_at"] = now
        except Exception:
            _keys_cache["tried_at"] = now - KEYS_MIN_REFRESH + 10
    if not _keys_cache["fetched_at"]:
        return None
    return _keys_cache["keys"].get(kid)


def rs256_valid(key: dict, signed: bytes, signature: bytes) -> bool:
    n = int.from_bytes(b64url_decode(key["n"]), "big")
    e = int.from_bytes(b64url_decode(key["e"]), "big")
    size = (n.bit_length() + 7) // 8
    sig_int = int.from_bytes(signature, "big")
    if size < 256 or len(signature) != size or sig_int >= n:
        return False
    digest = SHA256_DIGEST_INFO + hashlib.sha256(signed).digest()
    expected = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    return hmac.compare_digest(pow(sig_int, e, n).to_bytes(size, "big"), expected)


def verify_bot_jwt(creds: dict, auth_header: str | None, activity: dict) -> int | None:
    """Return None if valid, else HTTP error status code."""
    scheme, _, token = (auth_header or "").strip().partition(" ")
    if scheme.lower() != "bearer" or not token:
        return 401
    try:
        head_b64, claims_b64, sig_b64 = token.strip().split(".")
        header = json.loads(b64url_decode(head_b64))
        claims = json.loads(b64url_decode(claims_b64))
        signature = b64url_decode(sig_b64)
        kid, alg = str(header["kid"]), header["alg"]
        nbf, exp = float(claims.get("nbf", 0)), float(claims["exp"])
        iss, aud = claims["iss"], claims["aud"]
        token_url = claims.get("serviceurl") or claims.get("serviceUrl")
    except Exception:
        return 401

    if alg != "RS256":
        return 401
    key = get_signing_key(kid)
    if key is None:
        return 503 if not _keys_cache["fetched_at"] else 401
    if not rs256_valid(key, f"{head_b64}.{claims_b64}".encode("ascii"), signature):
        return 401
    if iss != BOT_ISSUER:
        return 401
    if not isinstance(aud, str) or aud.lower() != creds["microsoft_app_id"].lower():
        return 401
    now = time.time()
    if not (nbf - CLOCK_SKEW <= now <= exp + CLOCK_SKEW):
        return 401
    activity_url = activity.get("serviceUrl")
    if not isinstance(token_url, str) or not isinstance(activity_url, str) or \
            token_url.rstrip("/").lower() != activity_url.rstrip("/").lower():
        return 403
    if not activity.get("channelId") or activity["channelId"] not in (key.get("endorsements") or []):
        return 403
    # Enforce tenant match
    act_tenant = ((activity.get("channelData") or {}).get("tenant") or {}).get("id") or \
                 (activity.get("conversation") or {}).get("tenantId")
    if act_tenant and act_tenant.lower() != creds["tenant_id"].lower():
        return 403
    return None


def sha256_hex(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def clean_text(text: str) -> str:
    cleaned = re.sub(r"<at>.*?</at>", "", text or "", flags=re.IGNORECASE | re.DOTALL)
    return html.unescape(cleaned).strip()


def build_approval_card(prompt: str, req_id: str, badge: str | None = None) -> dict:
    body = [{"type": "TextBlock", "text": prompt, "wrap": True, "size": "Medium"}]
    if badge:
        body.append({"type": "TextBlock", "text": badge, "wrap": True, "weight": "Bolder", "spacing": "Medium"})
    card = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": body,
    }
    if not badge:
        card["actions"] = [
            {
                "type": "Action.Submit",
                "title": "✅ Approve",
                "style": "positive",
                "data": {"agent_action": "approve", "req_id": req_id, "prompt": prompt},
            },
            {
                "type": "Action.Submit",
                "title": "❌ Deny",
                "style": "destructive",
                "data": {"agent_action": "deny", "req_id": req_id, "prompt": prompt},
            },
        ]
    return {"contentType": "application/vnd.microsoft.card.adaptive", "content": card}


def build_pair_card(device_name: str, code: str, badge: str | None = None) -> dict:
    body = [
        {"type": "TextBlock", "text": f"Pair computer **{device_name}** with your AgentBot chat?", "wrap": True, "size": "Medium"},
    ]
    if badge:
        body.append({"type": "TextBlock", "text": badge, "wrap": True, "weight": "Bolder", "spacing": "Medium"})
    card = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": body,
    }
    if not badge:
        card["actions"] = [
            {
                "type": "Action.Submit",
                "title": "Connect",
                "style": "positive",
                "data": {"pair_action": "connect", "code": code, "device_name": device_name},
            },
            {
                "type": "Action.Submit",
                "title": "Cancel",
                "style": "destructive",
                "data": {"pair_action": "cancel", "code": code, "device_name": device_name},
            },
        ]
    return {"contentType": "application/vnd.microsoft.card.adaptive", "content": card}


def get_header(headers: dict, name: str) -> str | None:
    target = name.lower()
    for k, v in (headers or {}).items():
        if k.lower() == target:
            return v
    return None


def auth_device(headers: dict) -> dict | None:
    auth = get_header(headers, "Authorization") or ""
    scheme, _, key = auth.strip().partition(" ")
    if scheme.lower() != "bearer" or not key:
        return None
    res = table.get_item(Key={"pk": f"DEVKEY#{sha256_hex(key)}", "sk": "META"})
    item = res.get("Item")
    if not item or item.get("revoked"):
        return None
    return item


def handle_bot_webhook(body_str: str, headers: dict) -> dict:
    auth = get_header(headers, "Authorization")
    try:
        activity = json.loads(body_str)
        if not isinstance(activity, dict):
            return json_resp(400)
    except Exception:
        return json_resp(400)

    conv = activity.get("conversation") or {}
    conv_type = conv.get("conversationType") or ""

    # Legacy channel messages continue to SQS untouched until JohnPC migrates
    if conv_type != "personal":
        kwargs = {"QueueUrl": QUEUE_URL, "MessageBody": body_str}
        if auth is not None:
            kwargs["MessageAttributes"] = {"Authorization": {"DataType": "String", "StringValue": auth}}
        sqs.send_message(**kwargs)
        return json_resp(200)

    creds = get_bot_creds()
    err = verify_bot_jwt(creds, auth, activity)
    if err is not None:
        return json_resp(err)

    act_type = activity.get("type") or ""
    conv_id = conv.get("id") or ""
    service_url = (activity.get("serviceUrl") or "").rstrip("/")
    sender = activity.get("from") or {}
    aad_id = sender.get("aadObjectId") or ""
    user_name = sender.get("name") or ""

    # Remember user's personal conversation on install/update
    if act_type in ("installationUpdate", "conversationUpdate"):
        if aad_id and conv_id and service_url:
            table.put_item(Item={
                "pk": f"USER#{aad_id}",
                "sk": "META",
                "conv_id": conv_id,
                "service_url": service_url,
                "user_name": user_name,
            })
        return json_resp(200)

    if act_type != "message" or not aad_id or not conv_id:
        return json_resp(200)

    conv_enc = urllib.parse.quote(conv_id, safe="")
    value = activity.get("value")

    # 1. Pairing card button press (Connect / Cancel)
    if isinstance(value, dict) and value.get("pair_action") in ("connect", "cancel") and value.get("code"):
        action = value["pair_action"]
        code = str(value["code"]).upper()
        p_res = table.get_item(Key={"pk": f"PAIR_CODE#{code}", "sk": "META"})
        p_item = p_res.get("Item")
        if not p_item or p_item.get("status") != "pending_confirm" or p_item.get("aad_id") != aad_id:
            return json_resp(200)

        pair_token = p_item["pair_token"]
        device_name = p_item["device_name"]
        reply_to = activity.get("replyToId")

        if action == "connect":
            device_key = secrets.token_urlsafe(32)
            device_id = secrets.token_hex(8)
            key_hash = sha256_hex(device_key)
            table.put_item(Item={
                "pk": f"DEVKEY#{key_hash}",
                "sk": "META",
                "device_id": device_id,
                "device_name": device_name,
                "aad_id": aad_id,
                "user_name": user_name,
                "conv_id": conv_id,
                "service_url": service_url,
                "revoked": False,
                "created_at": int(time.time()),
            })
            table.update_item(
                Key={"pk": f"PAIR_CODE#{code}", "sk": "META"},
                UpdateExpression="SET #s = :s",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":s": "approved"},
            )
            table.update_item(
                Key={"pk": f"PAIR_TOKEN#{pair_token}", "sk": "META"},
                UpdateExpression="SET #s = :s, device_key_once = :dk, user_name = :un",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":s": "approved", ":dk": device_key, ":un": user_name},
            )
            badge = f"✅ Connected **{device_name}**"
        else:
            table.update_item(
                Key={"pk": f"PAIR_CODE#{code}", "sk": "META"},
                UpdateExpression="SET #s = :s",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":s": "cancelled"},
            )
            table.update_item(
                Key={"pk": f"PAIR_TOKEN#{pair_token}", "sk": "META"},
                UpdateExpression="SET #s = :s",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":s": "cancelled"},
            )
            badge = f"❌ Cancelled pairing **{device_name}**"

        if reply_to:
            act_enc = urllib.parse.quote(reply_to, safe="")
            try:
                bf_request(creds, service_url, "PUT", f"/v3/conversations/{conv_enc}/activities/{act_enc}", {
                    "type": "message",
                    "id": reply_to,
                    "attachments": [build_pair_card(device_name, code, badge=badge)],
                })
            except Exception:
                pass
        return json_resp(200)

    # 2. Check if message is inside a session thread (replyChain.id)
    act_id = str(activity.get("id") or "")
    reply_chain_id = str(((activity.get("channelData") or {}).get("replyChain") or {}).get("id") or "")
    in_thread = bool(reply_chain_id and reply_chain_id != act_id)

    if not in_thread:
        # Check for "pair <code>"
        raw_text = clean_text(activity.get("text") or "")
        m = re.match(r"^pair\s+([A-Za-z0-9_-]{8,})$", raw_text, flags=re.IGNORECASE)
        if m:
            code = m.group(1).upper()
            p_res = table.get_item(Key={"pk": f"PAIR_CODE#{code}", "sk": "META"})
            p_item = p_res.get("Item")
            now = int(time.time())
            if not p_item or p_item.get("status") != "waiting" or int(p_item.get("ttl", 0)) < now:
                try:
                    bf_request(creds, service_url, "POST", f"/v3/conversations/{conv_enc}/activities", {
                        "type": "message",
                        "text": "Invalid or expired pairing code. Run `teams login` again to get a fresh code.",
                    })
                except Exception:
                    pass
                return json_resp(200)

            table.update_item(
                Key={"pk": f"PAIR_CODE#{code}", "sk": "META"},
                UpdateExpression="SET #s = :s, aad_id = :a, user_name = :u, conv_id = :c, service_url = :su",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":s": "pending_confirm",
                    ":a": aad_id,
                    ":u": user_name,
                    ":c": conv_id,
                    ":su": service_url,
                },
            )
            try:
                bf_request(creds, service_url, "POST", f"/v3/conversations/{conv_enc}/activities", {
                    "type": "message",
                    "attachments": [build_pair_card(p_item["device_name"], code)],
                })
            except Exception:
                pass
            return json_resp(200)

        # Outside any session thread and not a pair command: check if user has a listener device
        l_res = table.get_item(Key={"pk": f"LISTENER#{aad_id}", "sk": "META"})
        l_item = l_res.get("Item")
        if l_item and l_item.get("device_id") and raw_text and act_id:
            listener_dev = l_item["device_id"]
            session_id = f"chat-{act_id}"
            now_ts = int(time.time())
            now_iso = datetime.now(timezone.utc).isoformat()
            ttl_24h = now_ts + 86400
            table.put_item(Item={
                "pk": f"DEV#{listener_dev}",
                "sk": f"SESS#{session_id}",
                "root_id": act_id,
                "title": raw_text[:64],
                "closed": False,
            })
            table.put_item(Item={
                "pk": f"ROOT#{conv_id}#{act_id}",
                "sk": "META",
                "device_id": listener_dev,
                "session_id": session_id,
                "aad_id": aad_id,
                "conv_id": conv_id,
                "service_url": service_url,
            })
            table.put_item(Item={
                "pk": f"INBOX#{listener_dev}",
                "sk": f"MSG#{int(time.time() * 1000)}#{act_id}",
                "id": act_id,
                "session_id": session_id,
                "kind": "text",
                "text": raw_text,
                "req_id": "",
                "decision": "",
                "received_at": now_iso,
                "ttl": ttl_24h,
            })
            return json_resp(200)

        try:
            bf_request(creds, service_url, "POST", f"/v3/conversations/{conv_enc}/activities", {
                "type": "message",
                "text": "Please reply inside a session's thread (or send `pair <code>` to connect a computer).",
            })
        except Exception:
            pass
        return json_resp(200)

    # 3. Inside a session thread: look up thread owner (scoped by conv_id + root_id)
    r_res = table.get_item(Key={"pk": f"ROOT#{conv_id}#{reply_chain_id}", "sk": "META"})
    r_item = r_res.get("Item")
    if not r_item or r_item.get("aad_id") != aad_id:
        return json_resp(200)

    device_id = r_item["device_id"]
    session_id = r_item["session_id"]
    now_ts = int(time.time())
    now_iso = datetime.now(timezone.utc).isoformat()
    msg_id = act_id or secrets.token_hex(8)
    ttl_24h = now_ts + 86400

    # 3a. Approval card button press
    if isinstance(value, dict) and value.get("agent_action") in ("approve", "deny") and value.get("req_id"):
        decision = value["agent_action"]
        req_id = str(value["req_id"])
        prompt = value.get("prompt") or ""

        # Record only the first press using conditional PutItem
        try:
            table.put_item(
                Item={"pk": f"REQ#{req_id}", "sk": "META", "decision": decision, "ttl": ttl_24h},
                ConditionExpression="attribute_not_exists(pk)",
            )
        except Exception:
            return json_resp(200)

        table.put_item(Item={
            "pk": f"INBOX#{device_id}",
            "sk": f"MSG#{int(time.time() * 1000)}#{msg_id}",
            "id": msg_id,
            "session_id": session_id,
            "kind": "decision",
            "text": "",
            "req_id": req_id,
            "decision": decision,
            "received_at": now_iso,
            "ttl": ttl_24h,
        })

        reply_to = activity.get("replyToId")
        if reply_to:
            badge = "✅ Approved" if decision == "approve" else "❌ Denied"
            act_enc = urllib.parse.quote(reply_to, safe="")
            try:
                bf_request(creds, service_url, "PUT", f"/v3/conversations/{conv_enc}/activities/{act_enc}", {
                    "type": "message",
                    "id": reply_to,
                    "attachments": [build_approval_card(prompt, req_id, badge=badge)],
                })
            except Exception:
                pass
        return json_resp(200)

    # 3b. Plain text reply in session thread
    raw_text = clean_text(activity.get("text") or "")
    if not raw_text:
        return json_resp(200)

    table.put_item(Item={
        "pk": f"INBOX#{device_id}",
        "sk": f"MSG#{int(time.time() * 1000)}#{msg_id}",
        "id": msg_id,
        "session_id": session_id,
        "kind": "text",
        "text": raw_text,
        "req_id": "",
        "decision": "",
        "received_at": now_iso,
        "ttl": ttl_24h,
    })
    return json_resp(200)


def handle_pair_start(body: dict) -> dict:
    device_name = str(body.get("device_name") or "computer")[:64]
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    code = "".join(secrets.choice(alphabet) for _ in range(8))
    pair_token = secrets.token_urlsafe(24)
    ttl = int(time.time()) + 600

    table.put_item(Item={
        "pk": f"PAIR_CODE#{code}",
        "sk": "META",
        "pair_token": pair_token,
        "device_name": device_name,
        "status": "waiting",
        "ttl": ttl,
    })
    table.put_item(Item={
        "pk": f"PAIR_TOKEN#{pair_token}",
        "sk": "META",
        "code": code,
        "status": "waiting",
        "ttl": ttl,
    })
    return json_resp(200, {"code": code, "pair_token": pair_token, "expires_in": 600})


def handle_pair_finish(body: dict) -> dict:
    pair_token = str(body.get("pair_token") or "")
    if not pair_token:
        return json_resp(400, {"error": "missing pair_token"})
    res = table.get_item(Key={"pk": f"PAIR_TOKEN#{pair_token}", "sk": "META"})
    item = res.get("Item")
    now = int(time.time())
    if not item or int(item.get("ttl", 0)) < now:
        return json_resp(410, {"error": "expired"})
    status = item.get("status")
    if status == "cancelled":
        return json_resp(403, {"error": "cancelled"})
    if status == "approved":
        dk = item.get("device_key_once")
        if not dk:
            return json_resp(410, {"error": "already claimed"})
        # Clear one-time plaintext key immediately
        table.update_item(
            Key={"pk": f"PAIR_TOKEN#{pair_token}", "sk": "META"},
            UpdateExpression="REMOVE device_key_once SET #s = :s",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":s": "claimed"},
        )
        return json_resp(200, {"device_key": dk, "user_name": item.get("user_name") or ""})
    return json_resp(202, {"status": status})


def handle_send(dev: dict, body: dict) -> dict:
    session_id = str(body.get("session_id") or "")
    kind = str(body.get("kind") or "text")
    text = str(body.get("text") or "")
    title = body.get("title")
    req_id = str(body.get("req_id") or "")
    idemp = str(body.get("idempotency_key") or "")

    if not session_id or not text:
        return json_resp(400, {"error": "session_id and text are required"})

    device_id = dev["device_id"]
    if idemp:
        i_res = table.get_item(Key={"pk": f"IDEMP#{device_id}#{idemp}", "sk": "META"})
        if i_res.get("Item"):
            return json_resp(200, {"message_id": i_res["Item"]["message_id"]})

    creds = get_bot_creds()
    conv_id = dev["conv_id"]
    service_url = dev["service_url"]
    conv_enc = urllib.parse.quote(conv_id, safe="")

    s_res = table.get_item(Key={"pk": f"DEV#{device_id}", "sk": f"SESS#{session_id}"})
    s_item = s_res.get("Item")

    if kind == "approval":
        activity = {"type": "message", "attachments": [build_approval_card(text, req_id or secrets.token_hex(4))]}
    else:
        activity = {"type": "message", "text": text}

    try:
        if not s_item or s_item.get("closed"):
            topic = str(title or session_id)[:128]
            if kind == "text":
                activity["text"] = f"**{topic}**\n\n{text}"
            res = bf_request(creds, service_url, "POST", f"/v3/conversations/{conv_enc}/activities", activity)
            root_id = str(res["id"])
            table.put_item(Item={
                "pk": f"DEV#{device_id}",
                "sk": f"SESS#{session_id}",
                "root_id": root_id,
                "title": topic,
                "closed": False,
            })
            table.put_item(Item={
                "pk": f"ROOT#{conv_id}#{root_id}",
                "sk": "META",
                "device_id": device_id,
                "session_id": session_id,
                "aad_id": dev["aad_id"],
                "conv_id": conv_id,
                "service_url": service_url,
            })
            msg_id = root_id
        else:
            root_id = s_item["root_id"]
            root_enc = urllib.parse.quote(root_id, safe="")
            res = bf_request(creds, service_url, "POST", f"/v3/conversations/{conv_enc}/replyChains/{root_enc}", activity)
            msg_id = str(res.get("id") or "")
    except urllib.error.HTTPError as e:
        if e.code == 403:
            return json_resp(403, {"error": "AgentBot is not installed for this user"})
        if 400 <= e.code < 500:
            return json_resp(e.code, {"error": f"Microsoft Bot Framework rejected request ({e.code})"})
        return json_resp(502, {"error": f"Microsoft Bot Framework error ({e.code})"})

    if idemp:
        table.put_item(Item={
            "pk": f"IDEMP#{device_id}#{idemp}",
            "sk": "META",
            "message_id": msg_id,
            "ttl": int(time.time()) + 86400,
        })

    return json_resp(200, {"message_id": msg_id})


def handle_poll(dev: dict, query: dict) -> dict:
    device_id = dev["device_id"]
    wait = min(max(int((query or {}).get("wait") or 0), 0), 20)
    session_filter = (query or {}).get("session_id") or ""
    session_prefix = (query or {}).get("session_prefix") or ""
    deadline = time.time() + wait

    while True:
        res = table.query(KeyConditionExpression=Key("pk").eq(f"INBOX#{device_id}"))
        items = res.get("Items") or []
        if session_filter:
            items = [i for i in items if i.get("session_id") == session_filter]
        elif session_prefix:
            items = [i for i in items if (i.get("session_id") or "").startswith(session_prefix)]
        if items or time.time() >= deadline:
            msgs = [{
                "id": i["id"],
                "session_id": i["session_id"],
                "kind": i["kind"],
                "text": i.get("text") or "",
                "req_id": i.get("req_id") or "",
                "decision": i.get("decision") or "",
                "received_at": i.get("received_at") or "",
            } for i in items]
            return json_resp(200, {"messages": msgs})
        time.sleep(min(1.5, max(0.2, deadline - time.time())))


def handle_ack(dev: dict, body: dict) -> dict:
    ids = set(str(x) for x in (body.get("ids") or []))
    if not ids:
        return json_resp(204)
    device_id = dev["device_id"]
    res = table.query(KeyConditionExpression=Key("pk").eq(f"INBOX#{device_id}"))
    for item in res.get("Items") or []:
        if item.get("id") in ids:
            table.delete_item(Key={"pk": item["pk"], "sk": item["sk"]})
    return json_resp(204)


def handle_close(dev: dict, body: dict) -> dict:
    session_id = str(body.get("session_id") or "")
    if not session_id:
        return json_resp(400, {"error": "session_id required"})
    device_id = dev["device_id"]
    s_res = table.get_item(Key={"pk": f"DEV#{device_id}", "sk": f"SESS#{session_id}"})
    s_item = s_res.get("Item")
    if s_item and not s_item.get("closed"):
        creds = get_bot_creds()
        conv_enc = urllib.parse.quote(dev["conv_id"], safe="")
        root_enc = urllib.parse.quote(s_item["root_id"], safe="")
        try:
            bf_request(creds, dev["service_url"], "POST", f"/v3/conversations/{conv_enc}/replyChains/{root_enc}", {
                "type": "message",
                "text": f"🔒 **Session closed:** {s_item.get('title') or session_id}",
            })
        except Exception:
            pass
        table.update_item(
            Key={"pk": f"DEV#{device_id}", "sk": f"SESS#{session_id}"},
            UpdateExpression="SET closed = :c",
            ExpressionAttributeValues={":c": True},
        )
    return json_resp(204)


def handle_listener(dev: dict, body: dict) -> dict:
    enabled = bool(body.get("enabled"))
    aad_id = dev["aad_id"]
    device_id = dev["device_id"]
    if enabled:
        table.put_item(Item={
            "pk": f"LISTENER#{aad_id}",
            "sk": "META",
            "device_id": device_id,
            "updated_at": int(time.time()),
        })
    else:
        l_res = table.get_item(Key={"pk": f"LISTENER#{aad_id}", "sk": "META"})
        l_item = l_res.get("Item")
        if l_item and l_item.get("device_id") == device_id:
            table.delete_item(Key={"pk": f"LISTENER#{aad_id}", "sk": "META"})
    return json_resp(204)


def handle_delete_device(dev: dict, headers: dict) -> dict:
    auth = get_header(headers, "Authorization") or ""
    scheme, _, key = auth.strip().partition(" ")
    if scheme.lower() != "bearer" or not key:
        return json_resp(401)
    l_res = table.get_item(Key={"pk": f"LISTENER#{dev['aad_id']}", "sk": "META"})
    l_item = l_res.get("Item")
    if l_item and l_item.get("device_id") == dev["device_id"]:
        table.delete_item(Key={"pk": f"LISTENER#{dev['aad_id']}", "sk": "META"})
    table.delete_item(Key={"pk": f"DEVKEY#{sha256_hex(key)}", "sk": "META"})
    return json_resp(204)


def handler(event, context):
    route_key = event.get("routeKey") or ""
    headers = event.get("headers") or {}
    query = event.get("queryStringParameters") or {}

    body_str = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body_str = base64.b64decode(body_str).decode("utf-8", errors="replace")
    if len(body_str.encode("utf-8")) > MAX_BODY:
        return json_resp(413)

    if route_key == "POST /api/messages":
        return handle_bot_webhook(body_str, headers)

    body = {}
    if body_str:
        try:
            body = json.loads(body_str)
        except Exception:
            return json_resp(400, {"error": "invalid json"})

    if route_key == "POST /pair/start":
        return handle_pair_start(body)
    if route_key == "POST /pair/finish":
        return handle_pair_finish(body)

    dev = auth_device(headers)
    if not dev:
        return json_resp(401, {"error": "unauthorized"})

    if route_key == "POST /send":
        return handle_send(dev, body)
    if route_key == "GET /poll":
        return handle_poll(dev, query)
    if route_key == "POST /ack":
        return handle_ack(dev, body)
    if route_key == "POST /close":
        return handle_close(dev, body)
    if route_key == "PUT /listener":
        return handle_listener(dev, body)
    if route_key == "DELETE /device":
        return handle_delete_device(dev, headers)

    return json_resp(404)
