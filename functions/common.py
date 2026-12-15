"""Спільний код функцій: доступ до Aurora PostgreSQL через RDS Data API.

Data API — це HTTPS-виклики (boto3 "rds-data"): функціям не потрібні VPC,
драйвер PostgreSQL чи власний пул з'єднань — з'єднаннями з базою керує AWS.
"""
import json
import logging
import os
import time

import boto3
from botocore.exceptions import ClientError

log = logging.getLogger()
log.setLevel(logging.INFO)

DB_CLUSTER_ARN = os.environ.get("DB_CLUSTER_ARN", "")
DB_SECRET_ARN = os.environ.get("DB_SECRET_ARN", "")
DB_NAME = os.environ.get("DB_NAME", "telemetry")
REGION = os.environ.get("AWS_REGION", "eu-central-1")

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")
RETRYABLE = {"DatabaseResumingException", "ServiceUnavailableError", "ThrottlingException"}


def _param(name, value):
    if value is None:
        v = {"isNull": True}
    elif isinstance(value, bool):
        v = {"booleanValue": value}
    elif isinstance(value, int):
        v = {"longValue": value}
    elif isinstance(value, float):
        v = {"doubleValue": value}
    else:
        v = {"stringValue": str(value)}
    return {"name": name, "value": v}


class Db:
    def __init__(self, client=None, max_wait_sec: float = 20.0):
        self.client = client or boto3.client("rds-data", region_name=REGION)
        self.max_wait = max_wait_sec
        self.schema_ready = False

    def execute(self, sql: str, params: dict = None) -> list:
        """Виконати SQL; повертає список рядків-словників.
        Якщо база на автопаузі (0 ACU), Data API відповідає DatabaseResumingException —
        чекаємо й повторюємо (відновлення ~15 с)."""
        args = dict(resourceArn=DB_CLUSTER_ARN, secretArn=DB_SECRET_ARN, database=DB_NAME,
                    sql=sql, formatRecordsAs="JSON")
        if params:
            args["parameters"] = [_param(k, v) for k, v in params.items()]
        deadline = time.monotonic() + self.max_wait
        delay = 1.0
        while True:
            try:
                resp = self.client.execute_statement(**args)
                return json.loads(resp.get("formattedRecords") or "[]")
            except ClientError as e:
                code = e.response.get("Error", {}).get("Code", "")
                if code in RETRYABLE and time.monotonic() + delay < deadline:
                    log.warning("db retry (%s), sleeping %.0fs", code, delay)
                    time.sleep(delay)
                    delay = min(delay * 2, 5)
                    continue
                raise

    def ensure_schema(self) -> None:
        if self.schema_ready:
            return
        with open(SCHEMA_PATH, encoding="utf-8") as f:
            sql = "\n".join(l for l in f if not l.strip().startswith("--"))
        try:
            self.execute(sql)
        except ClientError as e:  # паралельний CREATE з іншого контейнера — не проблема
            if "already exists" not in str(e):
                raise
        self.schema_ready = True


def http_response(status: int, body) -> dict:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, ensure_ascii=False, default=str),
    }
