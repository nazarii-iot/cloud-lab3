"""Validate the HTTP envelope and send the original JSON to SQS."""
import logging
from functools import lru_cache
import os
import boto3
from common import authorized, body, respond, validate_message, ValidationError

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def sqs():
    return boto3.client("sqs")


def handler(event, context):
    if not authorized(event):
        return respond(401, {"error": "Invalid or missing x-api-key"})
    try:
        raw, payload = body(event)
        validate_message(payload)
    except ValidationError as exc:
        return respond(400, {"error": str(exc)})
    try:
        result = sqs().send_message(QueueUrl=os.environ["QUEUE_URL"], MessageBody=raw)
    except Exception:
        log.exception("SQS send failed")
        return respond(503, {"error": "Queue unavailable; retry later"})
    return respond(202, {"message_id": result["MessageId"]})
