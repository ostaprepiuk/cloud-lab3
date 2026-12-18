"""Спільний код функцій: підключення до RDS PostgreSQL.

Функції processor і history працюють у тій самій VPC, що й база, і підключаються
драйвером pg8000 (чистий Python, лежить у Lambda layer). З'єднання створюється
один раз на екземпляр функції і перевикористовується між викликами.
"""
import json
import logging
import os
import ssl

log = logging.getLogger()
log.setLevel(logging.INFO)

DB_HOST = os.environ.get("DB_HOST", "")
DB_PORT = int(os.environ.get("DB_PORT", "5432"))
DB_NAME = os.environ.get("DB_NAME", "telemetry")
DB_USER = os.environ.get("DB_USER", "telemetry_admin")
DB_PASSWORD = os.environ.get("DB_PASSWORD", "")
REGION = os.environ.get("AWS_REGION", "eu-central-1")

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")
# Кореневі сертифікати RDS (кладе скрипт збірки в layer); без них — TLS без перевірки сертифіката
RDS_CA_PATH = "/opt/python/rds-ca-bundle.pem"


def _ssl_context() -> ssl.SSLContext:
    if os.path.exists(RDS_CA_PATH):
        ctx = ssl.create_default_context(cafile=RDS_CA_PATH)
        ctx.check_hostname = True
        return ctx
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


class Db:
    def __init__(self):
        self.conn = None
        self.schema_ready = False

    def _connect(self):
        import pg8000.native  # імпорт тут, щоб тести працювали без драйвера
        self.conn = pg8000.native.Connection(
            user=DB_USER, password=DB_PASSWORD, host=DB_HOST, port=DB_PORT, database=DB_NAME,
            ssl_context=_ssl_context(), timeout=10, application_name=os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "lab3"))
        log.info("db connected")
        return self.conn

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:  # noqa: BLE001
                pass
        self.conn = None

    def execute(self, sql: str, params: dict = None) -> list:
        """Виконати SQL з іменованими параметрами (:name); повертає список рядків-словників.
        Якщо з'єднання обірвалось (база перезапускалась, екземпляр довго простоював) —
        перепідключаємось і повторюємо один раз."""
        import pg8000.exceptions
        for attempt in (1, 2):
            conn = self.conn or self._connect()
            try:
                rows = conn.run(sql, **(params or {}))
                cols = [c["name"] for c in (conn.columns or [])]
                return [dict(zip(cols, r)) for r in rows] if rows else []
            except (pg8000.exceptions.InterfaceError, OSError, ssl.SSLError) as e:
                log.warning("db connection error (%s), reconnecting", e)
                self.close()
                if attempt == 2:
                    raise
        return []

    def ensure_schema(self) -> None:
        if self.schema_ready:
            return
        with open(SCHEMA_PATH, encoding="utf-8") as f:
            sql = f.read()
        try:
            self.execute(sql)
        except Exception as e:  # noqa: BLE001 — паралельний CREATE з іншого екземпляра
            if "already exists" not in str(e) and "duplicate key" not in str(e):
                raise
        self.schema_ready = True


def http_response(status: int, body) -> dict:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, ensure_ascii=False, default=str),
    }
