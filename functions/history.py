"""GET /sensors/{sensor_id}/history from Aurora or DynamoDB."""
import logging
from common import authorized, history_params, respond, ValidationError
import db
import storage

log = logging.getLogger(__name__)


def handler(event, context):
    if not authorized(event):
        return respond(401, {"error": "Invalid or missing x-api-key"})
    try:
        sid, start, end, limit, source = history_params(event)
    except ValidationError as exc:
        return respond(400, {"error": str(exc)})
    try:
        if source == "nosql":
            items = storage.raw_history(sid, start, end, limit)
        else:
            budget = min(15, context.get_remaining_time_in_millis() / 1000 - 2) if context is not None else 15
            items = db.read_history(sid, start, end, limit, retry_seconds=budget)
            for item in items:
                item["location"] = {"lat": item.pop("lat"), "lon": item.pop("lon")}
                if item.get("object_key") is None:
                    item.pop("object_key", None)
        for item in items:
            if item.get("sensor_type") == "camera" and item.get("object_key"):
                item["download_url"] = storage.read_url(item["object_key"])
                item["download_url_expires_in"] = 300
        return respond(200, items)
    except Exception:
        log.exception("History read failed")
        return respond(503, {"error": "Storage unavailable; retry later (Aurora may be resuming)"})
