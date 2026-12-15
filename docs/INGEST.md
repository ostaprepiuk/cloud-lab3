# Прийом даних у чергу (завдання 2)

`POST {api_base_url}/measurements` — API Gateway REST API з інтеграцією `AWS` → SQS `SendMessage` (файл `terraform/api.tf`). Функції на цьому шляху немає.

## Схема повідомлення

| Поле | Тип | Обов'язкове | Опис |
|---|---|---|---|
| `sensor_id` | string, 1–64, `[A-Za-z0-9_.:-]` | так | ідентифікатор датчика |
| `sensor_type` | string, одне з `temperature`, `humidity`, `illumination`, `camera` | так | тип датчика |
| `value` | number | так | виміряне значення |
| `unit` | string, 1–16 | так | одиниця (`C`/`F`/`K`, `%`, `lux`/`klx`, `bytes`) |
| `location` | object `{lat: −90..90, lon: −180..180}` | так | координати |
| `measured_at` | string, ISO 8601 UTC (`...Z`) | так | час вимірювання |
| `object_key` | string | лише камера | ключ знімка в S3 (бонус 7) |

Інших полів не допускаємо (`additionalProperties: false`). Повна JSON Schema: [`terraform/schemas/measurement.schema.json`](../terraform/schemas/measurement.schema.json). API Gateway перевіряє її сам (request validator + model).

Приклад:

```json
{
  "sensor_id": "temp-lviv-01",
  "sensor_type": "temperature",
  "value": 71.42,
  "unit": "F",
  "location": { "lat": 49.8397, "lon": 24.0297 },
  "measured_at": "2026-12-15T10:15:30.125Z"
}
```

## Відповіді

| Код | Коли | Тіло |
|---|---|---|
| `202 Accepted` | повідомлення в черзі | `{"message_id": "6f0c…", "status": "queued"}` (`message_id` = SQS MessageId) |
| `400 Bad Request` | тіло не відповідає схемі | `{"error": "validation failed", "details": "[object has missing required properties ([\"location\"])]"}` |
| `403 Forbidden` | немає або неправильний `x-api-key` | `{"error": "missing or invalid x-api-key"}` |
| `415` | `Content-Type` не `application/json` | — |
| `429` | перевищено ліміт usage plan (300 запитів/с) | — |
| `502` | SQS недоступна | `{"error": "queue unavailable"}` |

## Приклад curl

```bash
API=$(terraform -chdir=terraform output -raw api_base_url)
KEY=$(terraform -chdir=terraform output -raw api_key)

curl -i -X POST "$API/measurements" \
  -H "x-api-key: $KEY" -H "Content-Type: application/json" \
  -d '{"sensor_id":"temp-lviv-01","sensor_type":"temperature","value":71.4,"unit":"F",
       "location":{"lat":49.84,"lon":24.03},"measured_at":"2026-12-15T10:15:30.125Z"}'
# HTTP/1.1 202 Accepted
# {"message_id": "...", "status": "queued"}
```

PowerShell (у `curl.exe` складно екранувати лапки, тож простіше так):

```powershell
$API = terraform -chdir=terraform output -raw api_base_url
$KEY = terraform -chdir=terraform output -raw api_key
$body = @{ sensor_id="temp-lviv-01"; sensor_type="temperature"; value=71.4; unit="F";
           location=@{lat=49.84; lon=24.03}; measured_at=(Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ") } | ConvertTo-Json
Invoke-RestMethod -Method Post "$API/measurements" -Headers @{ "x-api-key" = $KEY } -ContentType "application/json" -Body $body
```

Невалідний запит (очікуємо 400): `python emulator/emulator.py --send-invalid`.

## Чому приймач не обробляє дані сам

1. **Швидка і стабільна відповідь.** Датчику важливо лише, що дані прийнято. Запис у чергу займає мілісекунди, а обробка (БД, перевірки, порівняння з попереднім значенням) — десятки–сотні мс і залежить від стану бази. З обробкою в приймачі затримка й помилки бази стали б затримкою й помилками для кожного датчика.
2. **Буфер для піків і збоїв.** Якщо обробник або база лежать, повідомлення чекають у черзі й обробляються пізніше. Без черги дані під час збою просто губились би.
3. **Незалежне масштабування.** Прийом масштабується сам (API Gateway), обробка — кількістю екземплярів Lambda, яку ми свідомо обмежуємо (`maximum_concurrency = 5`), щоб не перевантажити БД.
4. **Повторні спроби і DLQ** даються чергою «безкоштовно»: невдалу обробку можна повторити, бо повідомлення не втрачене.
5. **Ціна:** API Gateway → SQS без функції не платить за виклик Lambda на кожне повідомлення і не має холодних стартів на шляху прийому.

Валідація схеми на шлюзі — не «обробка»: вона відсіює сміття ще до черги, щоб клієнт одразу отримав `400`, а не дізнався про помилку ніколи.
