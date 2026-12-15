"""Чиста бізнес-логіка обробки показників (без AWS) — легко тестується.

Для кожного типу датчика:
  * temperature  — конвертація F/K -> °C, перевірка діапазону, стрибок відносно попереднього;
  * humidity     — перевірка діапазону 0–100 %, стрибок відносно попереднього;
  * illumination — конвертація klx -> lux, перевірка діапазону, стрибок відносно попереднього;
  * camera       — перевірка розміру знімка (до 1 МБ) і наявності object_key.
"""
from datetime import datetime, timezone

SENSOR_TYPES = ("temperature", "humidity", "illumination", "camera")

# діапазон фізично можливих значень (у нормалізованих одиницях)
RANGES = {
    "temperature": (-40.0, 85.0),        # °C — типовий діапазон промислового датчика
    "humidity": (0.0, 100.0),            # %
    "illumination": (0.0, 120000.0),     # lux (пряме сонце ~100 000)
    "camera": (1.0, 1024 * 1024.0),      # bytes, до 1 МБ
}
# різниця з попереднім показником, яку вважаємо аномальною
ANOMALY_DELTA = {"temperature": 5.0, "humidity": 15.0, "illumination": 8000.0}

NORMAL_UNIT = {"temperature": "C", "humidity": "%", "illumination": "lux", "camera": "bytes"}


class PoisonMessage(ValueError):
    """Повідомлення, яке неможливо обробити (повторні спроби не допоможуть)."""


def parse_time(value: str) -> datetime:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError) as e:
        raise PoisonMessage(f"bad measured_at: {value!r}") from e
    if dt.tzinfo is None:
        raise PoisonMessage("measured_at must contain timezone (UTC 'Z')")
    return dt.astimezone(timezone.utc)


def iso_ms(dt: datetime) -> str:
    """Єдиний формат часу (мс, UTC, 'Z') — однаковий для PostgreSQL і DynamoDB."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def convert(sensor_type: str, value: float, unit: str) -> float:
    u = unit.strip()
    if sensor_type == "temperature":
        if u in ("C", "°C", "celsius"):
            return value
        if u in ("F", "°F", "fahrenheit"):
            return (value - 32) * 5 / 9
        if u in ("K", "kelvin"):
            return value - 273.15
    elif sensor_type == "humidity":
        if u in ("%", "percent", "%RH"):
            return value
    elif sensor_type == "illumination":
        if u in ("lux", "lx"):
            return value
        if u in ("klx", "klux"):
            return value * 1000
    elif sensor_type == "camera":
        if u in ("bytes", "B"):
            return value
    raise PoisonMessage(f"unsupported unit {unit!r} for {sensor_type}")


def normalize(msg: dict) -> dict:
    """Перевірити й привести повідомлення до єдиного вигляду. Кидає PoisonMessage."""
    try:
        stype = msg["sensor_type"]
        if stype not in SENSOR_TYPES:
            raise PoisonMessage(f"unknown sensor_type {stype!r}")
        raw_value = float(msg["value"])
        raw_unit = str(msg["unit"])
        lat, lon = float(msg["location"]["lat"]), float(msg["location"]["lon"])
        sensor_id = str(msg["sensor_id"])
    except (KeyError, TypeError, ValueError) as e:
        if isinstance(e, PoisonMessage):
            raise
        raise PoisonMessage(f"malformed message: {e!r}") from e
    if stype == "camera" and not msg.get("object_key"):
        raise PoisonMessage("camera message without object_key")
    measured = parse_time(msg["measured_at"])
    return {
        "sensor_id": sensor_id,
        "sensor_type": stype,
        "value": round(convert(stype, raw_value, raw_unit), 3),
        "unit": NORMAL_UNIT[stype],
        "raw_value": raw_value,
        "raw_unit": raw_unit,
        "lat": lat,
        "lon": lon,
        "measured_at": iso_ms(measured),
        "object_key": msg.get("object_key"),
    }


def evaluate(m: dict, previous_value) -> dict:
    """Додати status і delta: out_of_range > anomaly > ok."""
    lo, hi = RANGES[m["sensor_type"]]
    delta = None if previous_value is None else round(m["value"] - previous_value, 3)
    if not lo <= m["value"] <= hi:
        status = "out_of_range"
    elif delta is not None and abs(delta) > ANOMALY_DELTA.get(m["sensor_type"], float("inf")):
        status = "anomaly"
    else:
        status = "ok"
    return {**m, "status": status, "delta": delta}
