"""Емулятор IoT-датчиків (лабораторна 3, завдання 1).

Три типи датчиків (температура, вологість, освітленість), у кожного свій
інтервал надсилання 20–100 мс. Кожне вимірювання — окремий HTTP POST
на {TARGET_URL}/measurements із заголовком x-api-key.

Бонус 7: датчик-камера раз на 10–30 с робить знімок (PNG до 1 МБ),
отримує одноразовий presigned URL у POST {TARGET_URL}/uploads,
завантажує файл напряму в S3 і надсилає звичайне повідомлення з object_key.

Запуск:
    python emulator.py                       # конфіг sensors.json + змінні оточення
    python emulator.py --duration 600
    python emulator.py --send-invalid        # 1 повідомлення, що не проходить валідацію (очікуємо 400)
    python emulator.py --send-poison         # 1 повідомлення, яке функція не зможе обробити (DLQ-демо)

Конфігурація: sensors.json, а поверх неї змінні оточення
    TARGET_URL, API_KEY, DURATION_SEC, CAMERA_ENABLED,
    INTERVAL_<ID_датчика>  (наприклад INTERVAL_TEMP_LVIV_01=20)
"""
import argparse
import json
import math
import os
import random
import signal
import struct
import sys
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests

MIN_INTERVAL_MS, MAX_INTERVAL_MS = 20, 100
SENSOR_TYPES = ("temperature", "humidity", "illumination")
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sensors.json")


# --------------------------------------------------------------------- config
def load_env_file(path: str) -> None:
    """Мінімальний парсер .env, щоб не тягнути python-dotenv."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def env_key(sensor_id: str) -> str:
    return "INTERVAL_" + "".join(c if c.isalnum() else "_" for c in sensor_id).upper()


def load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    cfg["target_url"] = os.getenv("TARGET_URL", cfg.get("target_url", "")).rstrip("/")
    cfg["api_key"] = os.getenv("API_KEY", cfg.get("api_key", ""))
    cfg["duration_sec"] = int(os.getenv("DURATION_SEC", cfg.get("duration_sec", 300)))
    cam = cfg.setdefault("camera", {"enabled": False})
    if "CAMERA_ENABLED" in os.environ:
        cam["enabled"] = os.environ["CAMERA_ENABLED"].lower() in ("1", "true", "yes")

    for s in cfg["sensors"]:
        if s["type"] not in SENSOR_TYPES:
            raise SystemExit(f"Невідомий тип датчика {s['type']!r}, дозволено: {SENSOR_TYPES}")
        s["interval_ms"] = int(os.getenv(env_key(s["id"]), s["interval_ms"]))
        if not MIN_INTERVAL_MS <= s["interval_ms"] <= MAX_INTERVAL_MS:
            raise SystemExit(f"{s['id']}: інтервал {s['interval_ms']} мс поза межами "
                             f"{MIN_INTERVAL_MS}–{MAX_INTERVAL_MS} мс")
    if cam.get("enabled") and not 10 <= int(cam.get("interval_sec", 20)) <= 30:
        raise SystemExit("Інтервал камери має бути 10–30 с")
    if not cfg["target_url"]:
        raise SystemExit("Не задано TARGET_URL")
    return cfg


# --------------------------------------------------------------------- values
class Generator:
    """Правдоподібні значення з добовим "трендом", шумом і рідкісними аномаліями."""

    def __init__(self, sensor: dict):
        self.s = sensor
        self.t0 = time.time()

    def value(self) -> float:
        t = time.time() - self.t0
        wave = math.sin(t / 60.0)  # повільна зміна
        kind, unit = self.s["type"], self.s["unit"]
        spike = random.random() < 0.01  # ~1 % аномальних значень
        if kind == "temperature":
            c = 21 + 3 * wave + random.gauss(0, 0.2) + (25 if spike else 0)
            return round(c * 9 / 5 + 32 if unit == "F" else c + 273.15 if unit == "K" else c, 2)
        if kind == "humidity":
            return round(120.0 if spike else 55 + 10 * wave + random.gauss(0, 1), 1)
        # illumination
        return round(-5.0 if spike else max(0.0, 15000 + 5000 * wave + random.gauss(0, 300)), 0)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def build_message(sensor: dict, value: float, unit: str, **extra) -> dict:
    msg = {
        "sensor_id": sensor["id"],
        "sensor_type": sensor["type"],
        "value": value,
        "unit": unit,
        "location": {"lat": sensor["lat"], "lon": sensor["lon"]},
        "measured_at": now_iso(),
    }
    msg.update(extra)
    return msg


def make_png(width: int = 480, height: int = 360) -> bytes:
    """Синтетичний "знімок" без сторонніх бібліотек (градієнт + шум), ~0.3–0.5 МБ."""
    shift = random.randint(0, 255)
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # filter type: None
        for x in range(width):
            n = random.randint(0, 40)
            rows += bytes(((x + shift) % 256, (y * 255 // height + n) % 256, (shift + n) % 256))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b""))


# --------------------------------------------------------------------- sending
class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.sent = {}
        self.errors = {}
        self.last_error = {}

    def ok(self, sid):
        with self.lock:
            self.sent[sid] = self.sent.get(sid, 0) + 1

    def fail(self, sid, err):
        with self.lock:
            self.errors[sid] = self.errors.get(sid, 0) + 1
            self.last_error[sid] = str(err)[:200]

    def line(self) -> str:
        with self.lock:
            ids = sorted(set(self.sent) | set(self.errors))
            parts = [f"{i}: sent={self.sent.get(i, 0)} err={self.errors.get(i, 0)}" for i in ids]
            total_s, total_e = sum(self.sent.values()), sum(self.errors.values())
        return f"TOTAL sent={total_s} errors={total_e} | " + " | ".join(parts)


class Emulator:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.url = cfg["target_url"]
        self.headers = {"x-api-key": cfg["api_key"], "Content-Type": "application/json"}
        self.stats = Stats()
        self.stop = threading.Event()
        self.local = threading.local()
        workers = max(8, sum(max(1, 200 // s["interval_ms"]) for s in cfg["sensors"]))
        self.pool = ThreadPoolExecutor(max_workers=workers)

    def session(self) -> requests.Session:
        if not hasattr(self.local, "s"):  # keep-alive з'єднання на потік
            self.local.s = requests.Session()
        return self.local.s

    def post_measurement(self, sid: str, msg: dict) -> None:
        try:
            r = self.session().post(f"{self.url}/measurements", json=msg, headers=self.headers, timeout=5)
            if r.status_code == 202:
                self.stats.ok(sid)
            else:
                self.stats.fail(sid, f"HTTP {r.status_code}: {r.text}")
        except requests.RequestException as e:
            self.stats.fail(sid, e)

    def sensor_loop(self, sensor: dict) -> None:
        gen = Generator(sensor)
        interval = sensor["interval_ms"] / 1000.0
        next_t = time.monotonic()
        while not self.stop.is_set():
            msg = build_message(sensor, gen.value(), sensor["unit"])
            self.pool.submit(self.post_measurement, sensor["id"], msg)
            next_t += interval
            delay = next_t - time.monotonic()
            if delay > 0:
                self.stop.wait(delay)
            else:
                next_t = time.monotonic()  # не встигаємо — не накопичуємо "борг"

    def camera_loop(self, cam: dict) -> None:
        sensor = {"id": cam["id"], "type": "camera", "lat": cam["lat"], "lon": cam["lon"]}
        s = requests.Session()
        while not self.stop.is_set():
            try:
                # 1) одноразове посилання на завантаження
                r = s.post(f"{self.url}/uploads", json={"sensor_id": cam["id"]}, headers=self.headers, timeout=10)
                r.raise_for_status()
                up = r.json()
                # 2) файл — напряму в об'єктне сховище, минаючи чергу й БД
                img = make_png()
                put = s.put(up["upload_url"], data=img, headers={"Content-Type": "image/png"}, timeout=30)
                put.raise_for_status()
                # 3) звичайне повідомлення в чергу з посиланням на об'єкт
                msg = build_message(sensor, len(img), "bytes", object_key=up["object_key"])
                self.post_measurement(cam["id"], msg)
            except Exception as e:  # noqa: BLE001
                self.stats.fail(cam["id"], e)
            self.stop.wait(random.uniform(10, 30) if cam.get("interval_sec") is None else cam["interval_sec"])

    def run(self, duration: int) -> int:
        threads = [threading.Thread(target=self.sensor_loop, args=(s,), daemon=True) for s in self.cfg["sensors"]]
        if self.cfg["camera"].get("enabled"):
            threads.append(threading.Thread(target=self.camera_loop, args=(self.cfg["camera"],), daemon=True))
        print(f"Емулятор: {len(threads)} датчиків -> {self.url}, тривалість {duration} с")
        for s in self.cfg["sensors"]:
            print(f"  {s['id']:<16} {s['type']:<13} кожні {s['interval_ms']} мс ({1000 // s['interval_ms']} повід./с)")
        for t in threads:
            t.start()
        started = time.monotonic()
        try:
            while True:
                left = duration - (time.monotonic() - started)
                if left <= 0 or self.stop.wait(min(5, left)):
                    break
                print(f"[{int(time.monotonic() - started):>4} с] {self.stats.line()}", flush=True)
        except KeyboardInterrupt:
            pass
        self.stop.set()
        self.pool.shutdown(wait=True)
        print("\n==== ПІДСУМОК ====")
        print(self.stats.line())
        for sid, err in self.stats.last_error.items():
            print(f"  остання помилка {sid}: {err}")
        return 0


# --------------------------------------------------------------------- one-shot demo messages
def send_one(cfg: dict, msg: dict, label: str) -> None:
    r = requests.post(f"{cfg['target_url']}/measurements", json=msg,
                      headers={"x-api-key": cfg["api_key"]}, timeout=10)
    print(f"{label}: HTTP {r.status_code} {r.text}")


def main() -> int:
    load_env_file(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
    ap = argparse.ArgumentParser(description="IoT sensor emulator")
    ap.add_argument("--config", default=CONFIG_PATH)
    ap.add_argument("--duration", type=int, help="секунд (за замовч. з конфігу, 300)")
    ap.add_argument("--send-invalid", action="store_true", help="надіслати повідомлення без обов'язкових полів")
    ap.add_argument("--send-poison", action="store_true", help="надіслати повідомлення, яке впаде в обробці (DLQ)")
    args = ap.parse_args()
    cfg = load_config(args.config)

    s0 = cfg["sensors"][0]
    if args.send_invalid:
        bad = build_message(s0, 1.0, s0["unit"])
        del bad["location"]
        bad["sensor_type"] = "pressure"
        send_one(cfg, bad, "invalid (очікуємо 400)")
        return 0
    if args.send_poison:
        # Проходить схему шлюзу (формат дати правильний), але 30 лютого не існує —
        # функція не зможе розібрати дату, і після 3 спроб повідомлення піде в DLQ.
        poison = build_message(s0, 1.0, s0["unit"])
        poison["sensor_id"] = "poison-demo"
        poison["measured_at"] = "2026-02-30T10:00:00Z"
        send_one(cfg, poison, "poison (очікуємо 202, потім DLQ)")
        return 0

    emu = Emulator(cfg)
    signal.signal(signal.SIGTERM, lambda *_: emu.stop.set())
    return emu.run(args.duration or cfg["duration_sec"])


if __name__ == "__main__":
    sys.exit(main())
