"""Local unit and handler integration tests with in-memory AWS service doubles."""
import base64
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch, Mock
from urllib.parse import urlsplit, parse_qs
from types import ModuleType
import ssl

os.environ.update(AWS_ACCESS_KEY_ID="local-test", AWS_SECRET_ACCESS_KEY="local-test", AWS_SESSION_TOKEN="local-test", AWS_DEFAULT_REGION="eu-north-1", AWS_EC2_METADATA_DISABLED="true")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "functions"))
import boto3
from botocore.exceptions import ClientError
from botocore.stub import Stubber
import common
import db
import history
import ingest
import processor
import storage
import upload

REAL_EXECUTE = db.execute


def payload(sid="test-01", kind="temperature", value=68, unit="F", at="2026-01-01T12:00:00.123456Z"):
    return {"sensor_id": sid, "sensor_type": kind, "value": value, "unit": unit, "location": {"lat": 49.8, "lon": 24.0}, "measured_at": at}


def request(data, key="local-key", **extra):
    return {"headers": {"X-Api-Key": key}, "body": json.dumps(data), **extra}


class Queue:
    def __init__(self):
        self.records = []

    def send_message(self, QueueUrl, MessageBody):
        mid = str(len(self.records) + 1)
        self.records.append({"messageId": mid, "body": MessageBody})
        return {"MessageId": mid}


class Dynamo:
    def __init__(self):
        self.items = {}

    def put_item(self, **kwargs):
        item = kwargs["Item"]
        key = (item["sensor_id"]["S"], item["measured_at"]["S"])
        if key in self.items:
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}, "Item": self.items[key]}, "PutItem")
        self.items[key] = deepcopy(item)
        return {}

    def query(self, **kwargs):
        vals = kwargs["ExpressionAttributeValues"]
        matches = sorted((key for key in self.items if key[0] == vals[":sid"]["S"] and vals[":start"]["S"] <= key[1] <= vals[":end"]["S"]), reverse=True)
        return {"Items": [self.items[k] for k in matches[:kwargs["Limit"]]]}


class Database:
    def __init__(self):
        self.items = {}
        self.fail = False

    def insert(self, rows, **kwargs):
        if self.fail:
            raise RuntimeError("test DB unavailable")
        n = 0
        for row in rows:
            key = (row["sensor_id"], row["measured_at"])
            if key not in self.items:
                n += 1
                self.items[key] = {**row, "processed_at": "2026-01-01T12:01:00.000000Z"}
        return n

    def read_history(self, sid, start, end, limit, **kwargs):
        keys = sorted((key for key in self.items if key[0] == sid and start <= key[1] <= end), reverse=True)
        return [deepcopy(self.items[k]) for k in keys[:limit]]


class FunctionsTest(unittest.TestCase):
    def setUp(self):
        self.queue, self.dynamo, self.database = Queue(), Dynamo(), Database()
        patches = [patch.dict(os.environ, {"API_KEY": "local-key", "QUEUE_URL": "fake", "RAW_TABLE": "raw", "IMAGE_BUCKET": "test-bucket", "DB_HOST": "example.cluster-abc.eu-north-1.rds.amazonaws.com", "DB_PORT": "5432", "DB_USER": "postgres", "DB_NAME": "postgres"}),
                   patch.object(ingest, "sqs", return_value=self.queue), patch.object(storage, "dynamo", return_value=self.dynamo),
                   patch.object(db, "insert_many", side_effect=self.database.insert), patch.object(db, "read_history", side_effect=self.database.read_history)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def get(self, sid, **params):
        return history.handler({"headers": {"x-api-key": "local-key"}, "pathParameters": {"sensor_id": sid}, "queryStringParameters": params}, None)

    def post(self, data):
        return ingest.handler(request(data), None)

    def test_ingest_preserves_body(self):
        raw = json.dumps(payload(), indent=2)
        event = {"headers": {"x-api-key": "local-key"}, "body": base64.b64encode(raw.encode()).decode(), "isBase64Encoded": True}
        response = ingest.handler(event, None)
        self.assertEqual(response["statusCode"], 202)
        self.assertEqual(json.loads(response["body"]), {"message_id": "1"})
        self.assertEqual(self.queue.records[0]["body"], raw)

    def test_invalid_and_unauthorized(self):
        self.assertEqual(ingest.handler(request(payload(), "wrong"), None)["statusCode"], 401)
        for x in ({}, {**payload(), "value": True}, {**payload(), "value": float("nan")}, {**payload(), "location": {"lat": 91, "lon": 24}}, {**payload(), "sensor_type": "other"}, {**payload(), "sensor_type": []}, {**payload(), "measured_at": "2026-01-01T00:00:00+02:00"}, {**payload(), "extra": 1}):
            with self.subTest(x=x):
                self.assertEqual(self.post(x)["statusCode"], 400)
        self.assertEqual(self.queue.records, [])
        self.assertEqual(ingest.handler({"headers": {"x-api-key": "local-key"}, "body": '{"a":1,"a":2}'}, None)["statusCode"], 400)

    def test_processing_history_idempotence_and_poison(self):
        a = payload()
        b = payload(at="2026-01-01T12:00:01Z", value=212)
        poison = payload(at="2026-01-01T12:00:02Z", unit="bad-unit")
        for data in (a, a, b, poison, payload("hum", "humidity", 115, "%"), payload("light", "light", -1, "lux")):
            self.assertEqual(self.post(data)["statusCode"], 202)
        with self.assertLogs(processor.log, level="INFO"):
            result = processor.handler({"Records": self.queue.records}, None)
        self.assertEqual(result, {"batchItemFailures": [{"itemIdentifier": "4"}]})
        self.assertEqual(len(self.database.items), 4)
        self.assertEqual(len(self.dynamo.items), 4)
        result = self.get("test-01")
        self.assertEqual(result["statusCode"], 200)
        rows = json.loads(result["body"])
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]["anomaly"])
        self.assertAlmostEqual(rows[1]["value"], 20)
        self.assertEqual(rows[1]["unit"], "C")
        self.assertFalse(rows[1]["anomaly"])
        self.assertEqual(rows[1]["location"], a["location"])
        raw = json.loads(self.get("test-01", source="nosql")["body"])
        self.assertEqual(raw, [b, a])
        for sid in ("hum", "light"):
            self.assertTrue(json.loads(self.get(sid)["body"])[0]["anomaly"])
        for source in ("sql", "nosql"):
            rows = json.loads(self.get("test-01", source=source, limit="1", **{"from": a["measured_at"], "to": a["measured_at"]})["body"])
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["measured_at"], a["measured_at"])

    def test_retry_after_sql_failure_and_conflict(self):
        a = payload()
        self.post(a)
        self.database.fail = True
        with self.assertLogs(processor.log, level="INFO"):
            result = processor.handler({"Records": self.queue.records}, None)
        self.assertEqual(result["batchItemFailures"], [{"itemIdentifier": "1"}])
        self.assertEqual(len(self.dynamo.items), 1)
        self.assertEqual(len(self.database.items), 0)
        self.database.fail = False
        self.assertEqual(processor.handler({"Records": self.queue.records}, None)["batchItemFailures"], [])
        self.assertEqual(len(self.database.items), 1)
        self.assertEqual(len(self.dynamo.items), 1)
        self.post({**a, "value": 999})
        with self.assertLogs(processor.log, level="INFO"):
            result = processor.handler({"Records": [self.queue.records[-1]]}, None)
        self.assertEqual(result["batchItemFailures"], [{"itemIdentifier": "2"}])

    def test_history_validation(self):
        for q in ({"limit": "0"}, {"limit": "101"}, {"limit": "x"}, {"source": "unknown"}, {"from": "yesterday"}, {"from": "2026-02-01T00:00:00Z", "to": "2026-01-01T00:00:00Z"}):
            self.assertEqual(self.get("test-01", **q)["statusCode"], 400)
        self.assertEqual(self.get("../invalid")["statusCode"], 400)
        self.assertEqual(json.loads(self.get("unknown")["body"]), [])
        self.assertEqual(common.timestamp("2026-01-01T02:00:00+02:00"), "2026-01-01T00:00:00.000000Z")

    def test_invalid_timezone_offsets(self):
        for at in ("2026-01-01T12:00:00+00:60", "2026-01-01T12:00:00+12:99", "2026-01-01T12:00:00+24:00"):
            with self.subTest(at=at):
                self.assertEqual(self.get("test-01", **{"from": at})["statusCode"], 400)
        self.assertEqual(common.timestamp("2026-01-01T12:00:00+05:30"), "2026-01-01T06:30:00.000000Z")

    def test_remaining_time_partial_batch(self):
        self.post(payload())
        self.post(payload(at="2026-01-01T12:00:01Z"))
        context = Mock()
        context.get_remaining_time_in_millis.side_effect = [29000, 11000, 8000]
        result = processor.handler({"Records": self.queue.records}, context)
        self.assertEqual(result, {"batchItemFailures": [{"itemIdentifier": "2"}]})
        self.assertEqual(len(self.database.items), 1)
        self.assertEqual(db.insert_many.call_args.kwargs["retry_seconds"], 6)

    def test_database_bounded_retries(self):
        clock, budgets = [0.0], []
        def advance(seconds):
            clock[0] += seconds
        def fail(sql, params, budget, **kwargs):
            budgets.append(budget)
            advance(budget)
            raise db.TransientDatabaseError("test timeout")
        with patch.object(db.time, "monotonic", side_effect=lambda: clock[0]), patch.object(db.time, "sleep", side_effect=advance), patch.object(db, "execute_once", side_effect=fail):
            with self.assertRaises((db.TransientDatabaseError, TimeoutError)):
                REAL_EXECUTE("SELECT 1", retry_seconds=13)
        self.assertGreater(len(budgets), 1)
        self.assertEqual(budgets[0], 10)
        self.assertLess(budgets[-1], 10)
        self.assertLessEqual(clock[0], 13)

    def test_database_resume_retry(self):
        clock = [0.0]
        def advance(seconds):
            clock[0] += seconds
        with patch.object(db.time, "monotonic", side_effect=lambda: clock[0]), patch.object(db.time, "sleep", side_effect=advance), patch.object(db, "execute_once", side_effect=[db.TransientDatabaseError("resuming"), 1]) as call:
            self.assertEqual(REAL_EXECUTE("SELECT 1", retry_seconds=15), 1)
        self.assertEqual(call.call_count, 2)

    def test_dynamo_pagination_and_sdk_model(self):
        sdk = boto3.client("dynamodb")
        a = payload(at="2026-01-01T12:00:01.000000Z")
        b = payload(at="2026-01-01T12:00:00.000000Z")
        key = {"sensor_id": {"S": a["sensor_id"]}, "measured_at": {"S": a["measured_at"]}}
        item_a = {**key, "raw_json": {"S": json.dumps(a)}}
        item_b = {"sensor_id": {"S": b["sensor_id"]}, "measured_at": {"S": b["measured_at"]}, "raw_json": {"S": json.dumps(b)}}
        args = {"TableName": "raw", "KeyConditionExpression": "sensor_id = :sid AND measured_at BETWEEN :start AND :end", "ExpressionAttributeValues": {":sid": {"S": a["sensor_id"]}, ":start": {"S": common.MIN_TIME}, ":end": {"S": common.MAX_TIME}}, "ScanIndexForward": False, "ConsistentRead": True}
        with Stubber(sdk) as stub:
            stub.add_response("put_item", {}, {"TableName": "raw", "Item": item_a, "ConditionExpression": "attribute_not_exists(sensor_id)", "ReturnValuesOnConditionCheckFailure": "ALL_OLD"})
            stub.add_response("query", {"Items": [item_a], "LastEvaluatedKey": key}, {**args, "Limit": 2})
            stub.add_response("query", {"Items": [item_b]}, {**args, "Limit": 1, "ExclusiveStartKey": key})
            with patch.object(storage, "dynamo", return_value=sdk):
                storage.save_raw(common.validate_message(a), json.dumps(a))
                self.assertEqual(storage.raw_history(a["sensor_id"], common.MIN_TIME, common.MAX_TIME, 2), [a, b])
            stub.assert_no_pending_responses()

    def test_camera_presign_and_history(self):
        self.assertEqual(upload.handler(request({"sensor_id": "cam", "size": 1048577, "content_type": "image/png"}), None)["statusCode"], 400)
        r = upload.handler(request({"sensor_id": "cam", "size": 123, "content_type": "image/png"}), None)
        self.assertEqual(r["statusCode"], 200)
        ticket = json.loads(r["body"])
        query = parse_qs(urlsplit(ticket["upload_url"]).query)
        self.assertEqual(query["X-Amz-Expires"], ["120"])
        self.assertEqual(set(query["X-Amz-SignedHeaders"][0].split(";")), {"content-length", "content-type", "host", "if-none-match"})
        self.assertEqual(ticket["headers"]["If-None-Match"], "*")
        item = payload("cam", "camera", 123, "bytes")
        item["object_key"] = ticket["object_key"]
        self.assertEqual(self.post(item)["statusCode"], 202)
        with patch.object(storage, "verify_image") as verify:
            self.assertEqual(processor.handler({"Records": self.queue.records}, None)["batchItemFailures"], [])
            verify.assert_called_once_with(item["object_key"], 123)
        for source in ("sql", "nosql"):
            item = json.loads(self.get("cam", source=source)["body"])[0]
            self.assertEqual(item["object_key"], ticket["object_key"])
            self.assertEqual(item["download_url_expires_in"], 300)
            self.assertEqual(parse_qs(urlsplit(item["download_url"]).query)["X-Amz-Expires"], ["300"])

    def fake_driver(self):
        package = ModuleType("pg8000")
        driver = Mock()
        driver.InterfaceError = type("InterfaceError", (Exception,), {})
        driver.DatabaseError = type("DatabaseError", (Exception,), {})
        package.dbapi = driver
        return package, driver

    def test_iam_token_and_tls(self):
        package, driver = self.fake_driver()
        sdk = Mock()
        sdk.generate_db_auth_token.return_value = "fake-iam-token"
        with patch.dict(sys.modules, {"pg8000": package}), patch.object(db, "rds", return_value=sdk):
            db.connect(8)
        sdk.generate_db_auth_token.assert_called_once_with(DBHostname=os.environ["DB_HOST"], Port=5432, DBUsername="postgres", Region="eu-north-1")
        kwargs = driver.connect.call_args.kwargs
        self.assertEqual(kwargs["password"], "fake-iam-token")
        self.assertEqual(kwargs["database"], "postgres")
        self.assertEqual(kwargs["timeout"], 8)
        self.assertTrue(kwargs["ssl_context"].check_hostname)
        self.assertEqual(kwargs["ssl_context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(kwargs["ssl_context"].minimum_version, ssl.TLSVersion.TLSv1_2)

    def test_postgres_statement_parameters_and_close(self):
        package, driver = self.fake_driver()
        conn = Mock()
        cur = conn.cursor.return_value
        cur.rowcount = 1
        cur.description = [("sensor_type",), ("count",)]
        cur.fetchall.return_value = [("temperature", 3)]
        with patch.dict(sys.modules, {"pg8000": package}), patch.object(db, "connect", return_value=conn):
            self.assertEqual(REAL_EXECUTE(db.INSERT, ('[{"value":1}]',)), 1)
            self.assertEqual(cur.execute.call_args.args, (db.INSERT, ('[{"value":1}]',)))
            self.assertEqual(REAL_EXECUTE("SELECT sensor_type, count(*) FROM measurements GROUP BY sensor_type", as_rows=True), [{"sensor_type": "temperature", "count": 3}])
            self.assertTrue(conn.autocommit)
            self.assertEqual(conn.close.call_count, 2)
        self.assertIn("ON CONFLICT (sensor_id, measured_at) DO NOTHING", db.INSERT)
        self.assertIn("ORDER BY measured_at DESC LIMIT %s", db.HISTORY)

    def test_postgres_transient_and_permanent_errors_close(self):
        package, driver = self.fake_driver()
        conn = Mock()
        cur = conn.cursor.return_value
        with patch.dict(sys.modules, {"pg8000": package}), patch.object(db, "connect", return_value=conn):
            cur.execute.side_effect = driver.DatabaseError({"C": "57P03"})
            with self.assertRaises(db.TransientDatabaseError):
                db.execute_once("SELECT 1", (), 10)
            cur.execute.side_effect = driver.DatabaseError({"C": "42601"})
            with self.assertRaises(driver.DatabaseError):
                db.execute_once("bad syntax", (), 10)
        self.assertEqual(conn.close.call_count, 2)

    def test_schema_and_database_counts_handlers(self):
        with patch.object(db, "initialize") as init, patch.object(db, "counts", return_value=[{"sensor_type":"light", "count":1}]):
            self.assertEqual(processor.handler({"action":"init_schema"}, None), {"status":"initialized"})
            init.assert_called_once()
            self.assertEqual(processor.handler({"action":"db_counts"}, None), [{"sensor_type":"light", "count":1}])


if __name__ == "__main__":
    unittest.main()
