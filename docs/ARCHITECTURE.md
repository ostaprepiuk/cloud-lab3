# Архітектура конвеєра

```mermaid
flowchart LR
    E["Емулятор датчиків<br/>(Python, Docker)<br/>temperature / humidity / illumination<br/>+ camera"]
    subgraph AWS["AWS (eu-central-1) — лише serverless"]
        GW["API Gateway REST API<br/>x-api-key + JSON Schema"]
        Q[("SQS<br/>sensors-measurements")]
        DLQ[("SQS DLQ<br/>3 невдалі спроби")]
        P["Lambda processor<br/>(диспетчер за sensor_type)"]
        DB[("Aurora PostgreSQL<br/>Serverless v2<br/>таблиця measurements")]
        DDB[("DynamoDB<br/>сирі показники")]
        H["Lambda history"]
        PS["Lambda presign"]
        S3[("S3<br/>знімки камери")]
    end
    U["Клієнт історії<br/>(curl / браузер)"]

    E -- "POST /measurements" --> GW
    GW -- "SendMessage (без функції)" --> Q
    Q -- "event source mapping, batch 10" --> P
    Q -. "maxReceiveCount=3" .-> DLQ
    P -- "Data API: INSERT ON CONFLICT" --> DB
    P -- "PutItem (умовний)" --> DDB
    U -- "GET /sensors/{id}/history" --> GW --> H
    H -- "Data API: SELECT" --> DB
    H -. "source=nosql: Query" .-> DDB
    E -- "POST /uploads" --> GW --> PS
    E -- "PUT presigned URL" --> S3
    H -. "presigned GET" .-> S3
```

| Компонент | Роль |
|---|---|
| **Емулятор** (`emulator/`) | Єдиний компонент, що працює як звичайний процес. Генерує показники 3 типів (+ камера), кожне вимірювання — окремий `POST`, рахує надіслані/помилки |
| **API Gateway REST API** | Публічна точка входу. Перевіряє `x-api-key` (usage plan, throttling 300 запитів/с), валідує тіло за JSON Schema (`terraform/schemas/measurement.schema.json`), кладе повідомлення в SQS напряму і відповідає `202` + `message_id` |
| **SQS `sensors-measurements`** | Буфер між прийомом і обробкою: згладжує піки, переживає збої обробника, гарантує доставку at-least-once |
| **SQS DLQ** | Повідомлення, які не вдалося обробити 3 рази, — для ручного розбору (бонус 5) |
| **Lambda `processor`** | Читає чергу батчами до 10, нормалізує, перевіряє, рахує відхилення, ідемпотентно пише в БД і DynamoDB |
| **Aurora PostgreSQL Serverless v2** | Реляційне сховище оброблених вимірювань; доступ через RDS Data API (HTTPS); `min_capacity = 0` — база засинає без навантаження |
| **Lambda `history`** | `GET /sensors/{sensor_id}/history` — історія з БД (або з DynamoDB, `source=nosql`) |
| **DynamoDB** | Сирі показники, PK `sensor_id`, SK `measured_at` (бонус 6) |
| **Lambda `presign` + S3** | Одноразові посилання для завантаження знімків напряму в S3 (бонус 7) |

Публічна адреса приймача: `terraform output api_base_url` → `https://<id>.execute-api.eu-central-1.amazonaws.com/v1`.

## Чому так

* **Шлюз → черга без функції.** Найдешевший і найшвидший прийом: немає холодних стартів і плати за Lambda на кожне повідомлення. Шлюз робить лише те, що можна зробити без коду: автентифікацію, валідацію, запис у чергу.
* **Черга між прийомом і обробкою.** Емулятор може надсилати 150 повідомлень/с, а обробник і база працюють у своєму темпі. Якщо обробник або база впали, повідомлення чекають у черзі (до 1 доби), а не губляться.
* **Data API замість драйвера PostgreSQL.** Функції поза VPC (без NAT і ENI), без сторонніх залежностей і без проблеми вичерпання з'єднань (див. [DATA.md](DATA.md)).
* **Усе serverless.** Без навантаження працюють лише сховища: Aurora на паузі (0 ACU), DynamoDB on-demand, S3 і SQS платні за запити.
