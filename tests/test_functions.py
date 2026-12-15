"""Модульні тести функцій без AWS: Data API і DynamoDB підмінено фейками.

    pip install boto3 pytest
    pytest -v tests
"""
import json
import os
import sys

import pytest

os.environ.setdefault("AWS_DEFAULT_REGION", "eu-central-1")
os.environ.setdefault("AWS_REGION", "eu-central-1")
os.environ.setdefault("BLOB_BUCKET", "test-bucket")
os.environ["RAW_TABLE"] = ""
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "functions"))

import history  # noqa: E402
import processing  # noqa: E402
import processor  # noqa: E402
from processing import PoisonMessage, evaluate, normalize  # noqa: E402


class FakeDb:
    """Імітує дві SQL-операції обробника: попередній показник і INSERT ON CONFLICT."""

    def __init__(self):
        self.rows = {}
        self.schema_ready = True

    def ensure_schema(self):
        pass

    def execute(self, sql, params=None):
        if sql.strip().startswith("SELECT value"):
            older = [r for (sid, t), r in self.rows.items()
                     if sid == params["sensor_id"] and t < params["measured_at"] and r["status"] != "out_of_range"]
            older.sort(key=lambda r: r["measured_at"], reverse=True)
            return [{"value": older[0]["value"]}] if older else []
        if sql.strip().startswith("INSERT"):
            key = (params["sensor_id"], params["measured_at"])
            if key in self.rows:
                return []
            self.rows[key] = params
            return [{"id": len(self.rows)}]
        raise AssertionError(sql)


class FakeTable:
    def __init__(self):
        self.items = {}

    def put_item(self, Item, ConditionExpression):
        from botocore.exceptions import ClientError
        key = (Item["sensor_id"], Item["measured_at"])
        if key in self.items:
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")
        self.items[key] = Item


@pytest.fixture
def env(monkeypatch):
    db, table = FakeDb(), FakeTable()
    monkeypatch.setattr(processor, "db", db)
    monkeypatch.setattr(processor, "_dynamo", table)
    return db, table


def msg(**over):
    m = {"sensor_id": "temp-1", "sensor_type": "temperature", "value": 71.6, "unit": "F",
         "location": {"lat": 49.84, "lon": 24.03}, "measured_at": "2026-12-15T10:00:00.000Z"}
    m.update(over)
    return m


def record(body, mid="m-1"):
    return {"messageId": mid, "body": body if isinstance(body, str) else json.dumps(body),
            "attributes": {"ApproximateReceiveCount": "1"}}


# ---------------------------------------------------------------- processing logic
def test_fahrenheit_converted_to_celsius():
    m = normalize(msg())
    assert m["unit"] == "C" and m["value"] == 22.0 and m["raw_unit"] == "F"


def test_klx_converted_to_lux():
    m = normalize(msg(sensor_type="illumination", value=1.5, unit="klx"))
    assert m["value"] == 1500 and m["unit"] == "lux"


def test_range_validation():
    assert evaluate(normalize(msg(sensor_type="humidity", value=120, unit="%")), None)["status"] == "out_of_range"
    assert evaluate(normalize(msg(sensor_type="illumination", value=-5, unit="lux")), None)["status"] == "out_of_range"


def test_anomaly_by_delta_from_previous():
    m = normalize(msg(value=22.0, unit="C"))
    assert evaluate(m, 21.5)["status"] == "ok"
    r = evaluate(m, 10.0)
    assert r["status"] == "anomaly" and r["delta"] == 12.0


def test_impossible_date_is_poison():
    with pytest.raises(PoisonMessage):
        normalize(msg(measured_at="2026-02-30T10:00:00Z"))


def test_time_normalized_to_ms():
    assert normalize(msg(measured_at="2026-12-15T10:00:00Z"))["measured_at"] == "2026-12-15T10:00:00.000Z"
    assert processing.iso_ms(processing.parse_time("2026-12-15T12:00:00+02:00")) == "2026-12-15T10:00:00.000Z"


# ---------------------------------------------------------------- processor handler
def test_redelivery_does_not_duplicate(env):
    db, table = env
    event = {"Records": [record(msg(), "a")]}
    assert processor.handler(event, None) == {"batchItemFailures": []}
    assert processor.handler(event, None) == {"batchItemFailures": []}  # повторна доставка
    assert len(db.rows) == 1 and len(table.items) == 1


def test_partial_batch_failure_reports_only_bad_message(env):
    db, _ = env
    event = {"Records": [
        record(msg(measured_at="2026-12-15T10:00:00.000Z"), "good-1"),
        record("not json at all", "bad-1"),
        record(msg(measured_at="2026-02-30T10:00:00Z"), "bad-2"),
        record(msg(measured_at="2026-12-15T10:00:01.000Z", value=72.0), "good-2"),
    ]}
    result = processor.handler(event, None)
    assert {f["itemIdentifier"] for f in result["batchItemFailures"]} == {"bad-1", "bad-2"}
    assert len(db.rows) == 2


def test_previous_value_used_for_delta(env):
    db, _ = env
    processor.handler({"Records": [record(msg(value=20.0, unit="C"), "1")]}, None)
    processor.handler({"Records": [record(msg(value=30.0, unit="C", measured_at="2026-12-15T10:00:05.000Z"), "2")]}, None)
    second = db.rows[("temp-1", "2026-12-15T10:00:05.000Z")]
    assert second["status"] == "anomaly" and second["delta"] == 10.0


# ---------------------------------------------------------------- history validation
def call_history(path_id="temp-1", **q):
    return history.handler({"pathParameters": {"sensor_id": path_id}, "queryStringParameters": q or None}, None)


def test_history_rejects_bad_params():
    assert call_history(**{"from": "yesterday"})["statusCode"] == 400
    assert call_history(limit="5000")["statusCode"] == 400
    assert call_history(**{"from": "2026-12-15T11:00:00Z", "to": "2026-12-15T10:00:00Z"})["statusCode"] == 400
    assert call_history(path_id="bad id!")["statusCode"] == 400


def test_history_passes_params_to_sql(monkeypatch):
    seen = {}

    class Db:
        def ensure_schema(self):
            pass

        def execute(self, sql, params):
            seen.update(params)
            return [{"sensor_id": "temp-1", "value": 22.0, "measured_at": "2026-12-15T10:00:00.000Z"}]

    monkeypatch.setattr(history, "db", Db())
    r = call_history(**{"from": "2026-12-15T09:00:00Z", "limit": "10"})
    body = json.loads(r["body"])
    assert r["statusCode"] == 200 and body["count"] == 1
    assert seen == {"sensor_id": "temp-1", "from_ts": "2026-12-15T09:00:00.000Z", "to_ts": "infinity", "limit": 10}
