import base64
import os
import boto3

sqs = boto3.client("sqs")
QUEUE_URL = os.environ["QUEUE_URL"]


def handler(event, context):
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8", errors="replace")

    headers = event.get("headers") or {}
    auth = None
    for k, v in headers.items():
        if k.lower() == "authorization":
            auth = v
            break

    kwargs = {"QueueUrl": QUEUE_URL, "MessageBody": body}
    if auth is not None:
        kwargs["MessageAttributes"] = {
            "Authorization": {"DataType": "String", "StringValue": auth}
        }

    sqs.send_message(**kwargs)
    return {"statusCode": 200, "body": ""}
