"""HTTP helpers and validation shared by the serverless handlers."""
import base64
import hmac
import json
import math
import os
import re
from datetime import datetime, timezone

SENSOR_TYPES = {"temperature", "humidity", "light", "camera"}
SENSOR_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", re.ASCII)
MAX_IMAGE = 1024 * 1024
MAX_BODY = 16 * 1024
MIN_TIME = "0001-01-01T00:00:00.000000Z"
MAX_TIME = "9999-12-31T23:59:59.999999Z"


class ValidationError(ValueError):
    pass


def json_dumps(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def reject_constant(value):
    raise ValidationError(f"Invalid JSON number: {value}")


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def parse_json(raw):
    try:
        if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_BODY:
            raise ValidationError("JSON body must be at most 16 KiB")
        return json.loads(raw, parse_constant=reject_constant, object_pairs_hook=reject_duplicate_keys)
    except (ValueError, RecursionError, UnicodeError) as exc:
        raise ValidationError(f"Invalid JSON: {exc}") from exc


def body(event):
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        try:
            raw = base64.b64decode(raw, validate=True).decode("utf-8")
        except (ValueError, UnicodeError) as exc:
            raise ValidationError("Invalid base64/UTF-8 body") from exc
    return raw, parse_json(raw)


def respond(code, data):
    return {"statusCode": code, "headers": {"content-type": "application/json; charset=utf-8", "cache-control": "no-store"}, "body": json_dumps(data)}


def authorized(event):
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    supplied = headers.get("x-api-key", "")
    expected = os.environ.get("API_KEY", "")
    return bool(expected) and isinstance(supplied, str) and hmac.compare_digest(supplied.encode(), expected.encode())


def sensor_id(value):
    if not isinstance(value, str) or not SENSOR_ID.fullmatch(value):
        raise ValidationError("sensor_id must contain 1-64 letters, digits, underscores or hyphens")
    return value


def timestamp(value, utc_only=False):
    if not isinstance(value, str) or not ISO.fullmatch(value):
        raise ValidationError("Time must be ISO 8601 with timezone, e.g. 2026-01-01T12:00:00Z")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if utc_only and dt.utcoffset().total_seconds() != 0:
            raise ValidationError("measured_at must be UTC")
        return dt.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError) as exc:
        raise ValidationError("Invalid ISO 8601 time or non-UTC measured_at") from exc


def number(value, label):
    if type(value) not in (int, float):
        raise ValidationError(f"{label} must be a finite number")
    try:
        n = float(value)
    except (ValueError, OverflowError) as exc:
        raise ValidationError(f"{label} is out of range") from exc
    if not math.isfinite(n):
        raise ValidationError(f"{label} must be a finite number")
    return n


def validate_message(data):
    if not isinstance(data, dict):
        raise ValidationError("Body must be a JSON object")
    if set(data) - {"sensor_id", "sensor_type", "value", "unit", "location", "measured_at", "object_key"}:
        raise ValidationError("Unknown measurement fields")
    sid = sensor_id(data.get("sensor_id"))
    kind = data.get("sensor_type")
    if not isinstance(kind, str) or kind not in SENSOR_TYPES:
        raise ValidationError("sensor_type must be temperature, humidity, light or camera")
    value = number(data.get("value"), "value")
    unit = data.get("unit")
    if not isinstance(unit, str) or not unit.strip() or len(unit) > 32 or not unit.isprintable():
        raise ValidationError("unit must be a non-empty string (max 32 characters)")
    location = data.get("location")
    if not isinstance(location, dict) or set(location) != {"lat", "lon"}:
        raise ValidationError("location must contain lat and lon")
    lat = number(location.get("lat"), "location.lat")
    lon = number(location.get("lon"), "location.lon")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValidationError("location coordinates out of range")
    measured_at = timestamp(data.get("measured_at"), utc_only=True)
    key = data.get("object_key")
    if kind == "camera":
        if not isinstance(key, str) or not re.fullmatch(rf"camera/{re.escape(sid)}/[0-9a-f]{{32}}\.png", key):
            raise ValidationError("camera object_key must be returned by the upload endpoint")
        if not value.is_integer() or not 1 <= value <= MAX_IMAGE:
            raise ValidationError("camera value must be a byte count between 1 and 1048576")
    elif "object_key" in data:
        raise ValidationError("object_key is only allowed for camera")
    return {"sensor_id": sid, "sensor_type": kind, "value": value, "unit": unit,
            "location": {"lat": lat, "lon": lon}, "measured_at": measured_at, "object_key": key}


def history_params(event):
    sid = sensor_id((event.get("pathParameters") or {}).get("sensor_id"))
    q = event.get("queryStringParameters") or {}
    start = timestamp(q["from"]) if "from" in q else MIN_TIME
    end = timestamp(q["to"]) if "to" in q else MAX_TIME
    if start > end:
        raise ValidationError("from must not be after to")
    try:
        limit = int(q.get("limit", "20"))
    except (ValueError, TypeError) as exc:
        raise ValidationError("limit must be an integer between 1 and 100") from exc
    if not 1 <= limit <= 100:
        raise ValidationError("limit must be between 1 and 100")
    source = q.get("source", "sql")
    if source not in ("sql", "nosql"):
        raise ValidationError("source must be sql or nosql")
    return sid, start, end, limit, source
