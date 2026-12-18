# Лабораторна 3 — конвеєр подій IoT-датчиків на serverless (AWS)

Емулятор датчиків → **API Gateway** → **SQS** → **Lambda** → **RDS PostgreSQL** (+ DynamoDB, S3) → **Lambda** історії.

```mermaid
flowchart LR
    E[Емулятор] -->|POST /measurements| GW[API Gateway]
    GW -->|SendMessage| Q[(SQS)]
    Q --> P[Lambda processor]
    Q -.->|3 спроби| DLQ[(DLQ)]
    P --> DB[(RDS PostgreSQL)]
    P --> D[(DynamoDB)]
    U[Клієнт] -->|GET /sensors/id/history| GW --> H[Lambda history]
    H --> DB
    H -.-> D
    E -->|POST /uploads| GW --> PS[Lambda presign]
    E -->|PUT| S3[(S3)]
```

Детально про архітектуру: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Публічна адреса приймача

`https://gonoes6ni8.execute-api.eu-central-1.amazonaws.com/v1` (`terraform output api_base_url`)

| Метод | Шлях | Призначення |
|---|---|---|
| POST | `/measurements` | прийом вимірювання → черга, `202` + `message_id` |
| GET | `/sensors/{sensor_id}/history?from=&to=&limit=&source=` | історія, від нових до старих |
| GET | `/stats` | що лежить у БД: кількість рядків за датчиком і статусом, затримка конвеєра |
| POST | `/uploads` | presigned URL для знімка камери |

Усі запити — із заголовком `x-api-key` (`terraform output -raw api_key`).

## Структура

```
emulator/          емулятор датчиків + Dockerfile + локальний приймач
functions/         код Lambda: processor.py, history.py, presign.py, processing.py, common.py, schema.sql
scripts/           build-layer.ps1 / .sh — збірка Lambda layer з драйвером PostgreSQL (pg8000)
terraform/         уся інфраструктура (API Gateway, SQS+DLQ, Lambda, VPC, RDS PostgreSQL, DynamoDB, S3, IAM)
tests/             модульні тести функцій (pytest, без AWS)
docs/              ARCHITECTURE, INGEST, PROCESSING, DATA, DLQ, NOSQL, BLOB
```

| Завдання | Документ |
|---|---|
| 1. Емулятор | [emulator/README.md](emulator/README.md) |
| 2. Прийом у чергу | [docs/INGEST.md](docs/INGEST.md) |
| 3. Обробка функціями | [docs/PROCESSING.md](docs/PROCESSING.md) |
| 4. Зберігання та історія | [docs/DATA.md](docs/DATA.md) |
| Бонус 5. DLQ | [docs/DLQ.md](docs/DLQ.md) |
| Бонус 6. NoSQL | [docs/NOSQL.md](docs/NOSQL.md) |
| Бонус 7. Знімки в S3 | [docs/BLOB.md](docs/BLOB.md) |

## Розгортання і демонстрація (PowerShell)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build-layer.ps1   # драйвер PostgreSQL -> build\layer.zip
cd terraform
terraform init
terraform apply                      # ~10–15 хв (довше за все створюється RDS)

$API = terraform output -raw api_base_url
$KEY = terraform output -raw api_key
cd ..

# 1. Емулятор на 5–10 хв (за бажання з камерою)
$env:TARGET_URL = $API; $env:API_KEY = $KEY; $env:CAMERA_ENABLED = "true"
python emulator\emulator.py --duration 600

# 2. Логи обробника в реальному часі (інше вікно)
aws logs tail /aws/lambda/sensors-processor --follow --region eu-central-1

# 3. Історія
Invoke-RestMethod "$API/sensors/temp-lviv-01/history?limit=5" -Headers @{ "x-api-key" = $KEY } | ConvertTo-Json -Depth 5
Invoke-RestMethod "$API/sensors/temp-lviv-01/history?limit=5&source=nosql" -Headers @{ "x-api-key" = $KEY } | ConvertTo-Json -Depth 5
Invoke-RestMethod "$API/sensors/cam-lviv-01/history?limit=1" -Headers @{ "x-api-key" = $KEY } | ConvertTo-Json -Depth 5

# 4. DLQ: див. docs/DLQ.md
python emulator\emulator.py --send-poison
```

Тести: `pip install --no-cache-dir boto3 pytest` → `pytest -v tests`.

**Після захисту: `terraform destroy`.** RDS працює й тарифікується весь час, поки існує, а DynamoDB і S3 зберігають дані.
