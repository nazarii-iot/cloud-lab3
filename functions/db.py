"""Aurora Express: PostgreSQL over verified TLS with short-lived IAM tokens."""
import os
import ssl
import time
from contextlib import suppress
from functools import lru_cache
import boto3
from common import json_dumps


class TransientDatabaseError(RuntimeError):
    """A connection, resume, or retryable SQL error."""


@lru_cache(maxsize=1)
def rds():
    return boto3.client("rds", region_name="eu-north-1")


@lru_cache(maxsize=1)
def tls_context():
    # The Express internet access gateway uses publicly trusted AWS root CAs.
    import certifi
    context = ssl.create_default_context(cafile=certifi.where())
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def connect(timeout):
    from pg8000 import dbapi
    host = os.environ["DB_HOST"]
    port = int(os.environ.get("DB_PORT", "5432"))
    user = os.environ["DB_USER"]
    token = rds().generate_db_auth_token(DBHostname=host, Port=port, DBUsername=user, Region="eu-north-1")
    return dbapi.connect(host=host, port=port, user=user, database=os.environ["DB_NAME"],
                         password=token, ssl_context=tls_context(), timeout=timeout,
                         application_name="cloud-lab3")


def execute_once(sql, parameters, timeout, *, as_rows=False):
    from pg8000 import dbapi
    connection = None
    try:
        connection = connect(timeout)
        connection.autocommit = True
        cursor = connection.cursor()
        # Server-side timeout also bounds statements if the client disconnects.
        cursor.execute("SET statement_timeout = %d" % max(1000, int(timeout * 1000)))
        cursor.execute(sql, parameters)
        if as_rows:
            columns = [column[0] for column in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]
        return cursor.rowcount
    except (dbapi.InterfaceError, OSError, TimeoutError) as exc:
        raise TransientDatabaseError("PostgreSQL connection unavailable") from exc
    except dbapi.DatabaseError as exc:
        details = exc.args[0] if exc.args else None
        code = details.get("C", "") if isinstance(details, dict) else ""
        # Includes IAM propagation during first deployment and database resume.
        if code.startswith("08") or code in {"57P01", "57P02", "57P03", "53300", "40001", "40P01", "57014", "28000", "28P01"}:
            raise TransientDatabaseError("PostgreSQL temporarily unavailable") from exc
        raise
    finally:
        if connection is not None:
            with suppress(Exception):
                connection.close()


def execute(sql, parameters=(), *, as_rows=False, retry_seconds=18):
    deadline = time.monotonic() + retry_seconds
    delay = 0.5
    while True:
        remaining = deadline - time.monotonic()
        if remaining < 1:
            raise TimeoutError("PostgreSQL time budget exhausted")
        try:
            return execute_once(sql, parameters, min(10, remaining), as_rows=as_rows)
        except TransientDatabaseError:
            if time.monotonic() + delay + 1 >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 3)


def initialize(retry_seconds=25):
    # The primary key provides the history index.
    execute("""CREATE TABLE IF NOT EXISTS measurements (
      sensor_id varchar(64) NOT NULL,
      measured_at timestamptz NOT NULL,
      sensor_type varchar(16) NOT NULL CHECK (sensor_type IN ('temperature','humidity','light','camera')),
      value double precision NOT NULL,
      unit varchar(32) NOT NULL,
      lat double precision NOT NULL CHECK (lat BETWEEN -90 AND 90),
      lon double precision NOT NULL CHECK (lon BETWEEN -180 AND 180),
      anomaly boolean NOT NULL,
      object_key text,
      processed_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (sensor_id, measured_at),
      CHECK ((sensor_type = 'camera') = (object_key IS NOT NULL))
    )""", retry_seconds=retry_seconds)
    # The primary key itself creates the B-tree index (sensor_id, measured_at).


INSERT = """INSERT INTO measurements
(sensor_id, measured_at, sensor_type, value, unit, lat, lon, anomaly, object_key)
SELECT sensor_id, CAST(measured_at AS timestamptz), sensor_type, value, unit, lat, lon, anomaly, object_key
FROM jsonb_to_recordset(CAST(%s AS jsonb)) AS x(
  sensor_id text, measured_at text, sensor_type text, value double precision,
  unit text, lat double precision, lon double precision, anomaly boolean, object_key text)
ON CONFLICT (sensor_id, measured_at) DO NOTHING"""


def insert_many(rows, *, retry_seconds=18):
    return execute(INSERT, (json_dumps(rows),), retry_seconds=retry_seconds)


HISTORY = """SELECT sensor_id, sensor_type, value, unit, lat, lon, anomaly, object_key,
 to_char(measured_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS measured_at,
 to_char(processed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS processed_at
FROM measurements
WHERE sensor_id = %s AND measured_at BETWEEN CAST(%s AS timestamptz) AND CAST(%s AS timestamptz)
ORDER BY measured_at DESC LIMIT %s"""


def read_history(sid, start, end, limit, *, retry_seconds=15):
    return execute(HISTORY, (sid, start, end, limit), as_rows=True, retry_seconds=retry_seconds)


def counts(*, retry_seconds=30):
    return execute("SELECT sensor_type, count(*) AS count FROM measurements GROUP BY sensor_type ORDER BY sensor_type", as_rows=True, retry_seconds=retry_seconds)
