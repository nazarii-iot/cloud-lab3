"""SQS batch dispatcher. Failed records are retried individually by SQS."""
import logging
from common import ValidationError, parse_json, validate_message
import db
import storage

log = logging.getLogger(__name__)
log.setLevel(logging.INFO)


def process(data):
    value, unit, kind = data["value"], data["unit"], data["sensor_type"]
    if kind == "temperature":
        if unit == "F":
            value = (value - 32) * (5 / 9)
        elif unit != "C":
            raise ValidationError("Temperature unit must be C or F")
        unit, anomaly = "C", not -40 <= value <= 85
    elif kind == "humidity":
        if unit != "%":
            raise ValidationError("Humidity unit must be %")
        anomaly = not 0 <= value <= 100
    elif kind == "light":
        if unit != "lux":
            raise ValidationError("Light unit must be lux")
        anomaly = not 0 <= value <= 120000
    elif kind == "camera":
        if unit != "bytes":
            raise ValidationError("Camera unit must be bytes")
        storage.verify_image(data["object_key"], int(value))
        anomaly = False
    else:
        raise ValidationError("Unknown sensor type")
    return {"sensor_id": data["sensor_id"], "measured_at": data["measured_at"], "sensor_type": kind,
            "value": value, "unit": unit, "lat": data["location"]["lat"], "lon": data["location"]["lon"],
            "anomaly": anomaly, "object_key": data["object_key"]}


def remaining_seconds(context):
    return context.get_remaining_time_in_millis() / 1000 if context is not None else 30


def handler(event, context):
    if event.get("action") == "init_schema" and "Records" not in event:
        db.initialize(retry_seconds=min(25, remaining_seconds(context) - 2))
        return {"status": "initialized"}
    if event.get("action") == "db_counts" and "Records" not in event:
        return db.counts(retry_seconds=min(25, remaining_seconds(context) - 2))
    ready, failed = [], []
    for record in event["Records"]:
        mid = record["messageId"]
        # Leave time to commit ready rows and return the partial-batch result.
        if remaining_seconds(context) < 12:
            failed.append({"itemIdentifier": mid})
            continue
        try:
            raw = record["body"]
            data = validate_message(parse_json(raw))
            row = process(data)
            storage.save_raw(data, raw)
            ready.append((mid, row))
        except Exception:
            failed.append({"itemIdentifier": mid})
            log.exception("Record failed: message_id=%s", mid)
    inserted = 0
    if ready:
        try:
            inserted = db.insert_many([row for _, row in ready],
                                      retry_seconds=min(18, remaining_seconds(context) - 2))
        except Exception:
            log.exception("Aurora batch write failed; retrying %s records", len(ready))
            failed.extend({"itemIdentifier": mid} for mid, _ in ready)
    log.info("Batch received=%d inserted=%d failed=%d", len(event["Records"]), inserted, len(failed))
    return {"batchItemFailures": failed}
