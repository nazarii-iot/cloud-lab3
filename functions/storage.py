"""DynamoDB raw data and private S3 camera images."""
from functools import lru_cache
import os
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from common import ValidationError, parse_json


@lru_cache(maxsize=1)
def dynamo():
    return boto3.client("dynamodb", config=Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 1}))


@lru_cache(maxsize=1)
def s3():
    return boto3.client("s3", config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"},
        connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 1}))


def save_raw(data, raw):
    key = {"sensor_id": {"S": data["sensor_id"]}, "measured_at": {"S": data["measured_at"]}}
    try:
        dynamo().put_item(TableName=os.environ["RAW_TABLE"], Item={**key, "raw_json": {"S": raw}},
                          ConditionExpression="attribute_not_exists(sensor_id)", ReturnValuesOnConditionCheckFailure="ALL_OLD")
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        old = exc.response.get("Item")
        if old is None:
            old = dynamo().get_item(TableName=os.environ["RAW_TABLE"], Key=key, ConsistentRead=True).get("Item")
        if not old or parse_json(old["raw_json"]["S"]) != parse_json(raw):
            raise ValidationError("Different payload already exists for sensor_id + measured_at") from exc
        # Same event, including a retry after DynamoDB succeeded but Aurora failed.


def raw_history(sid, start, end, limit):
    args = {"TableName": os.environ["RAW_TABLE"],
            "KeyConditionExpression": "sensor_id = :sid AND measured_at BETWEEN :start AND :end",
            "ExpressionAttributeValues": {":sid": {"S": sid}, ":start": {"S": start}, ":end": {"S": end}},
            "ScanIndexForward": False, "ConsistentRead": True}
    result = []
    while len(result) < limit:
        page = dynamo().query(**args, Limit=limit - len(result))
        result.extend(parse_json(item["raw_json"]["S"]) for item in page["Items"])
        if not page.get("LastEvaluatedKey"):
            break
        args["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return result


def verify_image(key, size):
    obj = s3().head_object(Bucket=os.environ["IMAGE_BUCKET"], Key=key)
    if obj["ContentLength"] != size or obj.get("ContentType") != "image/png":
        raise ValidationError("Camera object does not match its declared size or content type")


def read_url(key):
    return s3().generate_presigned_url("get_object", Params={"Bucket": os.environ["IMAGE_BUCKET"], "Key": key}, ExpiresIn=300)
