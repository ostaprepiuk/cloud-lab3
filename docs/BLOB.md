# Бінарні дані в об'єктному сховищі (бонус 7)

Четвертий тип датчика — **камера** (`camera` у `emulator/sensors.json`, вмикається `CAMERA_ENABLED=true`). Кожні 10–30 с вона робить синтетичний PNG-знімок ~0.3–0.5 МБ (ліміт — 1 МБ).

## Послідовність

```mermaid
sequenceDiagram
    participant C as Емулятор (камера)
    participant GW as API Gateway
    participant PS as Lambda presign
    participant S3 as S3 bucket (приватний)
    participant Q as SQS → processor → БД
    participant U as Клієнт історії
    participant H as Lambda history

    C->>GW: POST /uploads {"sensor_id": "cam-lviv-01"} (x-api-key)
    GW->>PS: виклик
    PS->>PS: key = camera/cam-lviv-01/2026/12/15/101530-ab12cd34.png<br/>generate_presigned_url(put_object, 10 хв)
    PS-->>C: {upload_url, object_key, expires_in: 600}
    C->>S3: PUT upload_url (тіло = PNG, Content-Type: image/png)
    S3-->>C: 200
    C->>GW: POST /measurements {sensor_type: "camera", value: <bytes>, unit: "bytes", object_key}
    GW->>Q: як звичайне вимірювання
    Q->>Q: processor перевіряє розмір, пише рядок з object_key в БД
    U->>GW: GET /sensors/cam-lviv-01/history
    GW->>H: виклик
    H->>H: для кожного рядка з object_key —<br/>generate_presigned_url(get_object, 10 хв)
    H-->>U: items[].image_url (дійсне 10 хв)
    U->>S3: GET image_url
```

Бакет (`terraform/storage.tf`): `block_public_access` (усі 4 прапорці), `BucketOwnerEnforced`, шифрування SSE-S3, видалення об'єктів через 7 днів. Доступ — лише через IAM: `presign` має `s3:PutObject` на `camera/*`, `history` — `s3:GetObject`.

## Чому бінарні дані не йдуть через чергу чи базу

* **Ліміти.** З серпня 2025 р. повідомлення SQS може мати до 1 МіБ (раніше 256 КіБ) — знімок 1 МБ разом з JSON-обгорткою і base64 (+33 %) у ліміт уже не влізе. До того ж SQS рахує кожні 64 КБ як окремий запит: знімок 1 МБ = 16 оплачуваних «запитів» замість одного.
* **Черга — для подій, а не для вантажу.** Обробнику потрібен факт «з'явився знімок такого розміру з такого датчика», а не самі байти. Гнати мегабайти через шлюз → чергу → Lambda → БД означає 4 рази копіювати й оплачувати одні й ті самі дані.
* **База.** BLOB у PostgreSQL роздуває таблицю й бекапи, витісняє корисні дані з кешу (shared buffers), уповільнює реплікацію, а гігабайт у базі коштує в рази дорожче, ніж у S3.
* **Об'єктне сховище** створене саме для цього: дешеве зберігання, необмежений обсяг, lifecycle-правила, віддача напряму клієнтові без нашого коду на шляху.
* **Розвантаження наших сервісів.** З presigned URL байти йдуть **напряму** між клієнтом і S3. Lambda лише підписує посилання (мілісекунди), а не стоїть посередині передачі.

## Що таке presigned URL

Звичайне HTTPS-посилання на конкретний об'єкт S3, у параметрах якого є **підпис** (AWS SigV4), зроблений обліковими даними того, хто його згенерував (роль функції), і **термін дії** (`X-Amz-Expires=600`):

```
https://sensors-snapshots-xxxx.s3.eu-central-1.amazonaws.com/camera/cam-lviv-01/…png
  ?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=…&X-Amz-Date=20261215T101530Z
  &X-Amz-Expires=600&X-Amz-SignedHeaders=content-type%3Bhost&X-Amz-Security-Token=…&X-Amz-Signature=…
```

* Підпис прив'язаний до **методу** (PUT або GET), **ключа** об'єкта і, для PUT, `Content-Type`. Змінити будь-що — підпис недійсний.
* Власник посилання може зробити рівно одну дію з одним об'єктом протягом 10 хв, **без облікових даних AWS** і при повністю приватному бакеті.
* Прав у посилання не більше, ніж у ролі, що його підписала. Якщо в ролі забрати право або сплине термін її тимчасових облікових даних, посилання перестане працювати.
* Обмеження: presigned **PUT** не обмежує розмір файлу. Для жорсткого ліміту 1 МБ на рівні S3 можна використати presigned **POST** з умовою `content-length-range`. У нас розмір додатково перевіряє обробник (`camera` > 1 МБ → `out_of_range`).

Термін 10 хв (вимога 5–15 хв): достатньо, щоб завантажити або переглянути знімок, але витік посилання (лог, історія браузера) недовго дає доступ.

## Перевірка

За 5-хвилинний прогін емулятора (18.12.2026) камера `cam-lviv-01` надіслала 15 знімків, і всі 15 записів у БД мають `status: ok`. Запит історії камери повертає `image_url`. Відкрите в браузері посилання показує сам знімок із приватного бакета, хоча доступу до бакета в браузера немає:

```powershell
$cam = Invoke-RestMethod "$API/sensors/cam-lviv-01/history?limit=1" -Headers @{ "x-api-key" = $KEY }
$cam.items[0].image_url
```

![Знімок камери, відкритий за presigned URL](img/camera-snapshot.png)
