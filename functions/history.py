"""GET /sensors/{sensor_id}/history?from=&to=&limit=&source=  (завдання 4, бонуси 6–7)
   GET /stats — зведення вмісту БД.

  from, to  — ISO 8601 (необов'язкові), limit — 1..1000 (за замовч. 100)
  source    — sql (за замовч., RDS PostgreSQL) або nosql (DynamoDB, сирі дані)
Відповідь — масив вимірювань від нових до старих. Для камери додається
image_url — presigned GET на 10 хв.
"""
import os
import re
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key
from botocore.client import Config

from common import REGION, Db, http_response
from processing import PoisonMessage, iso_ms, parse_time

RAW_TABLE = os.environ.get("RAW_TABLE", "")
BUCKET = os.environ.get("BLOB_BUCKET", "")
URL_TTL = int(os.environ.get("PRESIGN_TTL_SEC", "600"))
SENSOR_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

db = Db()
_s3 = boto3.client("s3", region_name=REGION, endpoint_url=f"https://s3.{REGION}.amazonaws.com",
                   config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
_dynamo = boto3.resource("dynamodb").Table(RAW_TABLE) if RAW_TABLE else None

HISTORY_SQL = """
SELECT sensor_id, sensor_type, value, unit, raw_value, raw_unit, lat, lon,
       to_char(measured_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS measured_at,
       status, delta, object_key
FROM measurements
WHERE sensor_id = :sensor_id
  AND measured_at >= CAST(:from_ts AS timestamptz)
  AND measured_at <= CAST(:to_ts AS timestamptz)
ORDER BY measured_at DESC
LIMIT :limit
"""


def presigned_get(key: str) -> str:
    return _s3.generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": key}, ExpiresIn=URL_TTL)


def _plain(v):
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return v


def from_sql(sensor_id, from_ts, to_ts, limit):
    db.ensure_schema()
    return db.execute(HISTORY_SQL, {"sensor_id": sensor_id, "from_ts": from_ts or "-infinity",
                                    "to_ts": to_ts or "infinity", "limit": limit})


def from_nosql(sensor_id, from_ts, to_ts, limit):
    # measured_at зберігається як рядок ISO з мс — лексикографічний порядок = хронологічний
    cond = Key("sensor_id").eq(sensor_id) & Key("measured_at").between(
        from_ts or "0000-01-01T00:00:00.000Z", to_ts or "9999-12-31T23:59:59.999Z")
    resp = _dynamo.query(KeyConditionExpression=cond, ScanIndexForward=False, Limit=limit)
    return [_plain(i) for i in resp.get("Items", [])]


STATS_SQL = """
SELECT sensor_id, sensor_type, status, count(*)::int AS count,
       to_char(max(measured_at) AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS last_measured_at
FROM measurements
GROUP BY sensor_id, sensor_type, status
ORDER BY sensor_id, status
"""


def stats_handler():
    """GET /stats — що зараз лежить у базі (для демонстрації: база в приватній мережі)."""
    db.ensure_schema()
    rows = db.execute(STATS_SQL)
    total = sum(r["count"] for r in rows)
    lag = db.execute("SELECT round(avg(extract(epoch FROM received_at - measured_at))::numeric, 3)::float AS avg_lag_sec, "
                     "max(extract(epoch FROM received_at - measured_at))::float AS max_lag_sec "
                     "FROM measurements WHERE received_at > now() - interval '10 minutes'")
    return http_response(200, {"total_rows": total, "by_sensor_and_status": rows,
                               "pipeline_lag_last_10_min": lag[0] if lag else None})


def handler(event, context):
    if event.get("resource") == "/stats":
        return stats_handler()
    sensor_id = (event.get("pathParameters") or {}).get("sensor_id", "")
    q = event.get("queryStringParameters") or {}
    if not SENSOR_ID_RE.match(sensor_id):
        return http_response(400, {"error": "invalid sensor_id"})
    try:
        from_ts = iso_ms(parse_time(q["from"])) if q.get("from") else None
        to_ts = iso_ms(parse_time(q["to"])) if q.get("to") else None
    except PoisonMessage as e:
        return http_response(400, {"error": str(e), "hint": "use ISO 8601, e.g. 2026-12-15T10:00:00Z"})
    if from_ts and to_ts and from_ts > to_ts:
        return http_response(400, {"error": "'from' must be before 'to'"})
    try:
        limit = int(q.get("limit", 100))
    except ValueError:
        return http_response(400, {"error": "limit must be an integer"})
    if not 1 <= limit <= 1000:
        return http_response(400, {"error": "limit must be between 1 and 1000"})

    source = q.get("source", "sql")
    if source == "nosql":
        if _dynamo is None:
            return http_response(501, {"error": "NoSQL store is not configured"})
        items = from_nosql(sensor_id, from_ts, to_ts, limit)
    elif source == "sql":
        items = from_sql(sensor_id, from_ts, to_ts, limit)
    else:
        return http_response(400, {"error": "source must be 'sql' or 'nosql'"})

    for it in items:
        if it.get("object_key") and BUCKET:
            it["image_url"] = presigned_get(it["object_key"])
            it["image_url_expires_in"] = URL_TTL

    return http_response(200, {"sensor_id": sensor_id, "source": source, "from": from_ts, "to": to_ts,
                                "limit": limit, "count": len(items), "items": items})
