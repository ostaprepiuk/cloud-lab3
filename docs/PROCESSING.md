# Обробка функціями (завдання 3)

## Потік даних

```mermaid
sequenceDiagram
    participant E as Емулятор
    participant GW as API Gateway
    participant Q as SQS
    participant P as Lambda processor
    participant DB as RDS PostgreSQL
    participant D as DynamoDB
    participant DLQ as DLQ

    E->>GW: POST /measurements (x-api-key, JSON)
    GW->>GW: перевірка ключа і JSON Schema
    GW->>Q: SendMessage(body)
    GW-->>E: 202 {message_id}
    Q->>P: батч до 10 повідомлень (event source mapping)
    loop для кожного повідомлення
        P->>P: normalize(): одиниці, час, поля
        P->>DB: SELECT попередній показник датчика
        P->>P: evaluate(): діапазон, відхилення, статус
        P->>DB: INSERT ... ON CONFLICT (sensor_id, measured_at) DO NOTHING
        P->>D: PutItem if attribute_not_exists
    end
    P-->>Q: batchItemFailures = [лише зіпсовані]
    Q->>Q: успішні видаляються, невдалі повертаються після visibility timeout
    Q->>DLQ: після 3-ї невдалої спроби
```

## Одна функція-диспетчер чи функція на тип

Обрано **одну функцію-диспетчер** (`functions/processor.py`) з розгалуженням за `sensor_type` у `functions/processing.py`:

* типи відрізняються лише правилами (одиниці, діапазон, поріг аномалії) — це словники `RANGES`, `ANOMALY_DELTA` і функція `convert()`, а не різні програми;
* спільні частини (ідемпотентний запис, пошук попереднього значення, DynamoDB, обробка помилок) — в одному місці;
* одна черга, одне event source mapping, одна роль IAM — менше інфраструктури;
* обмеження паралельності (`maximum_concurrency = 5`) захищає БД одним параметром, а не трьома.

Функція на тип мала б сенс, якби типи мали дуже різну логіку, навантаження чи власників (окремий деплой і масштабування). Тоді маршрутизацію робили б на рівні SNS-топіку з фільтрами підписок за атрибутом `sensor_type`: шлюз уже кладе його в атрибут повідомлення SQS, тож перехід не потребує змін в емуляторі.

## Що робить обробник для кожного типу

| Тип | Нормалізація | Перевірка діапазону | Відхилення від попереднього |
|---|---|---|---|
| temperature | `F`/`K` → `°C` (емулятор шле у `F`) | −40…85 °C → `out_of_range` | \|Δ\| > 5 °C → `anomaly` |
| humidity | `%` | 0…100 % → `out_of_range` | \|Δ\| > 15 % → `anomaly` |
| illumination | `klx` → `lux` | 0…120 000 lux → `out_of_range` | \|Δ\| > 8000 lux → `anomaly` |
| camera | `bytes` | 1 Б…1 МБ → `out_of_range` | — |

Емулятор навмисно генерує ~1 % аномальних значень, щоб ці гілки було видно в логах (`"status": "anomaly"`/`"out_of_range"`). Попереднє значення шукається серед показників **того ж датчика** з меншим `measured_at`, без `out_of_range`, тож один «стрибок» не робить аномальним і наступний нормальний показник. Оскільки повідомлення обробляються паралельно й не строго по порядку, «попереднє» — найближче з уже записаних. Для телеметрії з кроком 20–100 мс це прийнятне наближення.

## Ідемпотентність

SQS гарантує доставку **at-least-once**: те саме повідомлення може прийти двічі (функція впала після запису, але до підтвердження; сплив visibility timeout). Тому:

* **PostgreSQL:** природний ключ вимірювання — `(sensor_id, measured_at)`, на ньому `UNIQUE`. Запис `INSERT … ON CONFLICT (sensor_id, measured_at) DO NOTHING` — повтор нічого не змінює. `RETURNING id` повертає порожній результат, і в лог пишеться `"duplicate": true`.
* **DynamoDB:** `PutItem` з `ConditionExpression = attribute_not_exists(sensor_id)`. Повтор отримує `ConditionalCheckFailedException`, і ми його ігноруємо.
* **Ключ — дані вимірювання, а не `MessageId`.** Якщо емулятор сам повторить `POST` (наприклад, через таймаут), SQS дасть новий `MessageId`, але `(sensor_id, measured_at)` той самий, тож дубля не буде.

Перевірено тестом `tests/test_functions.py::test_redelivery_does_not_duplicate`.

## Що відбувається з повідомленням, яке не вдається обробити

1. Обробник ловить виняток **для кожного повідомлення окремо** і повертає `{"batchItemFailures": [{"itemIdentifier": "<messageId>"}]}` лише для зіпсованих (`function_response_types = ["ReportBatchItemFailures"]`). Решта батчу вважається успішною, і SQS її видаляє. Без цього одне погане повідомлення змушувало б повторювати весь батч із 10.
2. Невдале повідомлення лишається в черзі й стає видимим знову через `visibility_timeout = 180 с`.
3. Після **3** невдалих спроб (`maxReceiveCount = 3`) SQS переносить його в **DLQ** `sensors-measurements-dlq` (див. [DLQ.md](DLQ.md)) і перестає повторювати.
4. У лог пишеться `{"event": "failed", "error": ..., "poison": true|false, "receive_count": N, "body": ...}`.

Помилки бувають двох видів:
* **«Отруйні» дані** (`PoisonMessage`: неіснуюча дата `2026-02-30`, невідома одиниця, тіло не JSON) — повтор не допоможе, повідомлення гарантовано дійде до DLQ;
* **тимчасові** (обірвалось з'єднання з базою, база перезавантажується) — функція один раз перепідключається сама (`Db.execute()`), а якщо не вийшло, допоможе повтор через чергу.

## Логи в реальному часі (для захисту)

```powershell
aws logs tail /aws/lambda/sensors-processor --follow --region eu-central-1
```

Для кожного батчу пишеться рядок `{"event": "batch", "size": 10, "ok": 9, "anomaly": 1, ...}`, а для аномалій, дублів і помилок — окремі рядки з деталями.
