"""Обробник черги (лабораторна 3, завдання 3).

Одна функція-диспетчер: SQS -> Lambda (batch до 10 повідомлень).
Розгалуження за sensor_type — у processing.normalize/evaluate.

Ідемпотентність:
  * PostgreSQL: INSERT ... ON CONFLICT (sensor_id, measured_at) DO NOTHING;
  * DynamoDB:   PutItem з умовою attribute_not_exists — повторна доставка не створює дубль.

Помилки: повертаємо batchItemFailures лише для зіпсованих повідомлень — решта
батчу підтверджується. Зіпсоване повідомлення після 3 спроб іде в DLQ.
"""
import json
import os
from decimal import Decimal

import boto3
from botocore.exceptions import ClientError

from common import Db, log
from processing import PoisonMessage, evaluate, normalize

RAW_TABLE = os.environ.get("RAW_TABLE", "")

db = Db()  # одне з'єднання на екземпляр функції, перевикористовується між викликами
_dynamo = boto3.resource("dynamodb").Table(RAW_TABLE) if RAW_TABLE else None

PREVIOUS_SQL = """
SELECT value FROM measurements
WHERE sensor_id = :sensor_id
  AND measured_at < CAST(:measured_at AS timestamptz)
  AND status <> 'out_of_range'
ORDER BY measured_at DESC
LIMIT 1
"""

INSERT_SQL = """
INSERT INTO measurements
  (sensor_id, sensor_type, value, unit, raw_value, raw_unit, lat, lon,
   measured_at, status, delta, object_key, message_id)
VALUES
  (:sensor_id, :sensor_type, :value, :unit, :raw_value, :raw_unit, :lat, :lon,
   CAST(:measured_at AS timestamptz), :status, :delta, :object_key, :message_id)
ON CONFLICT (sensor_id, measured_at) DO NOTHING
RETURNING id
"""


def save_raw(msg: dict, m: dict, message_id: str) -> bool:
    """Бонус 6: сире повідомлення в DynamoDB (PK sensor_id, SK measured_at)."""
    if _dynamo is None:
        return False
    item = json.loads(json.dumps(msg), parse_float=Decimal)
    item["sensor_id"] = m["sensor_id"]
    item["measured_at"] = m["measured_at"]  # нормалізований формат, щоб сортування було коректним
    item["message_id"] = message_id
    try:
        _dynamo.put_item(Item=item, ConditionExpression="attribute_not_exists(sensor_id)")
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False  # дубль — уже збережено
        raise


def process_record(record: dict) -> dict:
    message_id = record["messageId"]
    try:
        msg = json.loads(record["body"])
    except json.JSONDecodeError as e:
        raise PoisonMessage(f"body is not JSON: {e}") from e
    if not isinstance(msg, dict):
        raise PoisonMessage("body is not a JSON object")

    m = normalize(msg)
    prev = db.execute(PREVIOUS_SQL, {"sensor_id": m["sensor_id"], "measured_at": m["measured_at"]})
    result = evaluate(m, prev[0]["value"] if prev else None)
    inserted = db.execute(INSERT_SQL, {**result, "message_id": message_id})
    raw_saved = save_raw(msg, m, message_id)
    return {"message_id": message_id, "sensor_id": m["sensor_id"], "type": m["sensor_type"],
            "value": result["value"], "unit": result["unit"], "status": result["status"],
            "delta": result["delta"], "duplicate": not inserted, "raw_saved": raw_saved,
            "receive_count": record.get("attributes", {}).get("ApproximateReceiveCount")}


def handler(event, context):
    db.ensure_schema()
    failures = []
    stats = {"ok": 0, "out_of_range": 0, "anomaly": 0, "duplicate": 0, "failed": 0}
    for record in event.get("Records", []):
        try:
            r = process_record(record)
            stats["duplicate" if r["duplicate"] else r["status"]] += 1
            if r["status"] != "ok" or r["duplicate"]:
                log.info(json.dumps({"event": "processed", **r}, default=str))
        except Exception as e:  # noqa: BLE001 — будь-яка помилка = повторити саме це повідомлення
            stats["failed"] += 1
            log.error(json.dumps({"event": "failed", "message_id": record.get("messageId"),
                                  "error": repr(e), "poison": isinstance(e, PoisonMessage),
                                  "receive_count": record.get("attributes", {}).get("ApproximateReceiveCount"),
                                  "body": record.get("body", "")[:500]}))
            failures.append({"itemIdentifier": record["messageId"]})
    log.info(json.dumps({"event": "batch", "size": len(event.get("Records", [])), **stats}))
    return {"batchItemFailures": failures}
