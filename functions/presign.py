"""POST /uploads {"sensor_id": "..."} -> одноразове посилання на завантаження знімка в S3 (бонус 7).

Знімок не йде через API Gateway / чергу / БД: емулятор робить PUT прямо в S3
за presigned URL, а потім надсилає звичайне повідомлення з object_key.
"""
import json
import os
import re
import uuid
from datetime import datetime, timezone

import boto3
from botocore.client import Config

from common import REGION, http_response

BUCKET = os.environ["BLOB_BUCKET"]
URL_TTL = int(os.environ.get("PRESIGN_TTL_SEC", "600"))  # 10 хв (вимога: 5–15)
SENSOR_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

_s3 = boto3.client("s3", region_name=REGION, endpoint_url=f"https://s3.{REGION}.amazonaws.com",
                   config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))


def handler(event, context):
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return http_response(400, {"error": "invalid JSON"})
    sensor_id = body.get("sensor_id", "") if isinstance(body, dict) else ""
    if not SENSOR_ID_RE.match(str(sensor_id)):
        return http_response(400, {"error": "sensor_id is required ([A-Za-z0-9_.:-], up to 64)"})

    now = datetime.now(timezone.utc)
    key = f"camera/{sensor_id}/{now:%Y/%m/%d}/{now:%H%M%S}-{uuid.uuid4().hex[:8]}.png"
    url = _s3.generate_presigned_url(
        "put_object",
        Params={"Bucket": BUCKET, "Key": key, "ContentType": "image/png"},
        ExpiresIn=URL_TTL,
    )
    return http_response(200, {"upload_url": url, "object_key": key, "expires_in": URL_TTL,
                               "method": "PUT", "content_type": "image/png", "max_bytes": 1024 * 1024})
