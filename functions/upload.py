"""Issue a short-lived, size-bound, non-overwriting S3 PUT URL."""
import logging
import os
from uuid import uuid4
from common import authorized, body, respond, sensor_id, MAX_IMAGE, ValidationError
import storage

log = logging.getLogger(__name__)


def handler(event, context):
    if not authorized(event):
        return respond(401, {"error": "Invalid or missing x-api-key"})
    try:
        _, data = body(event)
        if not isinstance(data, dict):
            raise ValidationError("Body must be a JSON object")
        sid = sensor_id(data.get("sensor_id"))
        size = data.get("size")
        if type(size) is not int or not 1 <= size <= MAX_IMAGE:
            raise ValidationError("size must be an integer between 1 and 1048576 bytes")
        if data.get("content_type") != "image/png":
            raise ValidationError("content_type must be image/png")
    except ValidationError as exc:
        return respond(400, {"error": str(exc)})
    key = f"camera/{sid}/{uuid4().hex}.png"
    try:
        url = storage.s3().generate_presigned_url("put_object", Params={"Bucket": os.environ["IMAGE_BUCKET"], "Key": key,
            "ContentType": "image/png", "ContentLength": size, "IfNoneMatch": "*"}, ExpiresIn=120, HttpMethod="PUT")
        return respond(200, {"upload_url": url, "object_key": key, "expires_in": 120,
                             "headers": {"Content-Type": "image/png", "Content-Length": str(size), "If-None-Match": "*"}})
    except Exception:
        log.exception("Could not sign upload URL")
        return respond(503, {"error": "Upload signing unavailable"})
