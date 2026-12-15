# Сховище та історія (завдання 4)

## Схема таблиці

Файл [`functions/schema.sql`](../functions/schema.sql). Таблицю створює сама функція при холодному старті (`CREATE TABLE IF NOT EXISTS`), окремий крок міграції не потрібен.

| Колонка | Тип | Призначення |
|---|---|---|
| `id` | `BIGSERIAL PK` | сурогатний ключ |
| `sensor_id` | `VARCHAR(64)` | датчик |
| `sensor_type` | `VARCHAR(16)` + `CHECK` | тип |
| `value`, `unit` | `DOUBLE`, `VARCHAR` | нормалізоване значення (°C, %, lux, bytes) |
| `raw_value`, `raw_unit` | `DOUBLE`, `VARCHAR` | як надіслав датчик (для аудиту) |
| `lat`, `lon` | `DOUBLE` | координати |
| `measured_at` | `TIMESTAMPTZ` | час вимірювання |
| `received_at` | `TIMESTAMPTZ DEFAULT now()` | час запису (видно затримку конвеєра) |
| `status` | `VARCHAR(16)` | `ok` / `out_of_range` / `anomaly` |
| `delta` | `DOUBLE NULL` | відхилення від попереднього показника |
| `object_key` | `TEXT NULL` | ключ знімка в S3 (камера) |
| `message_id` | `VARCHAR(64)` | SQS MessageId для трасування |

Обмеження та індекс: `CONSTRAINT uq_measurements_sensor_time UNIQUE (sensor_id, measured_at)`.

### Одна таблиця з полем типу, а не таблиця на тип

* Усі типи мають **однакову структуру**: одне числове значення + одиниця + координати + час. Окремі таблиці повторювали б ту саму схему тричі.
* Запит історії йде **за датчиком**, а не за типом: з однією таблицею це один SQL, а з трьома треба спершу з'ясувати, в якій таблиці датчик.
* Новий тип датчика — це нове значення в `CHECK`, а не нова таблиця, нові індекси і зміна коду запитів.
* Таблиця на тип була б виправдана, якби в типів були **різні набори полів** (наприклад, GPS-трек або вектор із 3 осей акселерометра) або дуже різні вимоги до зберігання (камера). Для камери ми й так зберігаємо в БД лише ключ об'єкта.

### Індекс

Унікальний B-tree індекс `(sensor_id, measured_at)` робить дві речі:
1. гарантує ідемпотентність запису (`ON CONFLICT`);
2. обслуговує запит історії: `WHERE sensor_id = ? AND measured_at BETWEEN ? AND ? ORDER BY measured_at DESC LIMIT ?` — це рівність за першою колонкою і діапазон за другою. PostgreSQL читає індекс у зворотному напрямку (`Index Scan Backward`), без сортування й без перегляду інших датчиків, і зупиняється після `limit` рядків.

Порядок колонок важливий: індекс `(measured_at, sensor_id)` для цього запиту майже не допоміг би.

## Запит історії

`GET {api_base_url}/sensors/{sensor_id}/history?from=&to=&limit=` (заголовок `x-api-key`), функція `functions/history.py`.

| Параметр | За замовчуванням | Обмеження |
|---|---|---|
| `from` | без нижньої межі | ISO 8601, напр. `2026-12-15T10:00:00Z` або з `+02:00` |
| `to` | без верхньої межі | ISO 8601, `from ≤ to` |
| `limit` | 100 | 1…1000 |
| `source` | `sql` | `sql` (Aurora) або `nosql` (DynamoDB, бонус 6) |

Приклад:

```bash
curl -s -H "x-api-key: $KEY" \
  "$API/sensors/temp-lviv-01/history?from=2026-12-15T10:00:00Z&to=2026-12-15T10:05:00Z&limit=3"
```

```json
{
  "sensor_id": "temp-lviv-01",
  "source": "sql",
  "from": "2026-12-15T10:00:00.000Z",
  "to": "2026-12-15T10:05:00.000Z",
  "limit": 3,
  "count": 3,
  "items": [
    {"sensor_id": "temp-lviv-01", "sensor_type": "temperature", "value": 22.41, "unit": "C",
     "raw_value": 72.34, "raw_unit": "F", "lat": 49.8397, "lon": 24.0297,
     "measured_at": "2026-12-15T10:04:59.950Z", "status": "ok", "delta": 0.03, "object_key": null},
    {"sensor_id": "temp-lviv-01", "sensor_type": "temperature", "value": 22.38, "unit": "C",
     "raw_value": 72.28, "raw_unit": "F", "lat": 49.8397, "lon": 24.0297,
     "measured_at": "2026-12-15T10:04:59.900Z", "status": "ok", "delta": -0.02, "object_key": null},
    {"sensor_id": "temp-lviv-01", "sensor_type": "temperature", "value": 36.4, "unit": "C",
     "raw_value": 97.52, "raw_unit": "F", "lat": 49.8397, "lon": 24.0297,
     "measured_at": "2026-12-15T10:04:59.850Z", "status": "anomaly", "delta": 14.02, "object_key": null}
  ]
}
```

> ⟨після запуску замінити на реальну відповідь⟩

Помилкові параметри дають `400` з поясненням (`"from" must be before "to"`, `limit must be between 1 and 1000`, …).

Вміст БД для захисту (без клієнта PostgreSQL, через той самий Data API):

```powershell
aws rds-data execute-statement --region eu-central-1 `
  --resource-arn (terraform -chdir=terraform output -raw db_cluster_arn) `
  --secret-arn  (terraform -chdir=terraform output -raw db_secret_arn) `
  --database telemetry --format-records-as JSON `
  --sql "SELECT sensor_type, status, count(*) FROM measurements GROUP BY 1,2 ORDER BY 1,2"
```

## Як функція підключається до бази

Через **RDS Data API** (`boto3.client("rds-data").execute_statement`, модуль `functions/common.py`):

* функція робить HTTPS-запит до сервісу Data API з ARN кластера, ARN секрету і SQL з іменованими параметрами (`:sensor_id`), тож SQL-ін'єкції неможливі;
* пароль бази генерує і зберігає **Secrets Manager** (`manage_master_user_password = true`). Функція його не бачить: Data API сам бере секрет за ARN, а роль функції має лише `rds-data:ExecuteStatement` на цей кластер і `secretsmanager:GetSecretValue` на цей секрет;
* у репозиторії й `tfvars` паролів немає, ARN передаються через змінні оточення, які задає Terraform;
* функції **не в VPC**: не потрібні NAT Gateway, VPC endpoints і мережеві інтерфейси, а холодний старт коротший. База в приватних підмережах без жодного вхідного правила в security group;
* клієнт `boto3` створюється поза `handler`, тож один екземпляр функції перевикористовує HTTPS-з'єднання між викликами;
* база з `min_capacity = 0` після 5 хв простою стає на паузу. Перший запит отримує `DatabaseResumingException`, і `Db.execute()` чекає та повторює до 20 с (відновлення ~15 с).

## Чому кількість одночасних з'єднань — обмеження для serverless

* Lambda масштабується **екземплярами**: кожен екземпляр — окремий процес, який обробляє один виклик за раз. 100 паралельних викликів = 100 екземплярів = 100 окремих з'єднань із базою, якщо кожен відкриває своє.
* Пулу з'єднань «на весь сервіс» немає: кожен екземпляр має свій пул, і екземпляри не діляться з'єднаннями.
* У PostgreSQL кожне з'єднання — окремий процес сервера з власною пам'яттю. `max_connections` залежить від розміру інстансу і для малих баз становить десятки–сотні. Сплеск у черзі → Lambda масштабується до сотень екземплярів → `FATAL: too many connections` → помилки → повтори → ще більше з'єднань.
* Екземпляри Lambda живуть хвилинами після останнього виклику й **тримають відкриті з'єднання**, які база мусить обслуговувати, хоча роботи вже немає.
* Відкривати нове з'єднання на кожен виклик теж погано: TLS + автентифікація PostgreSQL додають десятки мс до кожного виклику.

Що зроблено в цьому проєкті:
1. **Data API** — з'єднаннями з базою керує AWS. Функції роблять HTTPS-запити, а не тримають TCP-з'єднання з PostgreSQL.
2. **`maximum_concurrency = 5`** на event source mapping — не більше 5 одночасних обробників незалежно від довжини черги. Черга просто довше розбирається, а база не перевантажується.
3. **Батчі по 10** — менше викликів функції на ту саму кількість повідомлень.

Альтернатива для звичайного RDS — **RDS Proxy** (`aws_db_proxy`): проксі тримає невеликий пул з'єднань до бази і мультиплексує на нього тисячі клієнтських з'єднань від Lambda.
