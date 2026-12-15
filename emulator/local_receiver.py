"""Локальний приймач для перевірки емулятора без хмари.

Імітує поведінку API Gateway: перевіряє x-api-key і обов'язкові поля,
відповідає 202 + message_id або 400 з описом помилки. Повідомлення не
обробляє, лише рахує (як черга). Для камери віддає локальний "presigned" URL.

    python local_receiver.py            # слухає http://localhost:8080, ключ "local-key"
    TARGET_URL=http://localhost:8080 API_KEY=local-key python emulator.py --duration 30
"""
import json
import os
import re
import threading
import time
import uuid
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

API_KEY = os.getenv("LOCAL_API_KEY", "local-key")
PORT = int(os.getenv("PORT", "8080"))
TYPES = {"temperature", "humidity", "illumination", "camera"}
ISO_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$")

counts = Counter()
lock = threading.Lock()


def validate(m) -> list:
    errs = []
    if not isinstance(m, dict):
        return ["body must be a JSON object"]
    if not isinstance(m.get("sensor_id"), str) or not m.get("sensor_id"):
        errs.append("sensor_id: required string")
    if m.get("sensor_type") not in TYPES:
        errs.append(f"sensor_type: must be one of {sorted(TYPES)}")
    if not isinstance(m.get("value"), (int, float)) or isinstance(m.get("value"), bool):
        errs.append("value: required number")
    if not isinstance(m.get("unit"), str):
        errs.append("unit: required string")
    loc = m.get("location")
    if not (isinstance(loc, dict) and all(isinstance(loc.get(k), (int, float)) for k in ("lat", "lon"))):
        errs.append("location: required object {lat, lon}")
    if not (isinstance(m.get("measured_at"), str) and ISO_UTC.match(m["measured_at"])):
        errs.append("measured_at: ISO 8601 UTC, e.g. 2026-01-01T10:00:00.000Z")
    return errs


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):  # тиша замість логу на кожен запит
        pass

    def do_POST(self):
        if self.headers.get("x-api-key") != API_KEY:
            return self._send(403, {"message": "Forbidden"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"null")
        except json.JSONDecodeError:
            return self._send(400, {"error": "invalid JSON"})
        if self.path == "/uploads":
            key = f"camera/{body.get('sensor_id', 'unknown')}/{uuid.uuid4()}.png"
            return self._send(200, {"upload_url": f"http://localhost:{PORT}/blob/{key}",
                                    "object_key": key, "expires_in": 600})
        if self.path != "/measurements":
            return self._send(404, {"error": "not found"})
        errs = validate(body)
        if errs:
            with lock:
                counts["400"] += 1
            return self._send(400, {"error": "validation failed", "details": errs})
        with lock:
            counts[body["sensor_type"]] += 1
        self._send(202, {"message_id": str(uuid.uuid4()), "status": "queued"})

    def do_PUT(self):
        n = int(self.headers.get("Content-Length", 0))
        self.rfile.read(n)
        with lock:
            counts["blob_bytes"] += n
        self._send(200, {})


def reporter():
    while True:
        time.sleep(5)
        with lock:
            print("receiver:", dict(counts), flush=True)


if __name__ == "__main__":
    threading.Thread(target=reporter, daemon=True).start()
    print(f"Local receiver on http://localhost:{PORT} (x-api-key: {API_KEY})")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
