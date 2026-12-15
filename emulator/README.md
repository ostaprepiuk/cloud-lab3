# Емулятор датчиків

Три датчики (температура у °F, вологість у %, освітленість у lux) і, за бажання, камера. У кожного свій інтервал 20–100 мс. Кожне вимірювання — окремий `POST {TARGET_URL}/measurements` із заголовком `x-api-key`. Кожні 5 с друкує кількість надісланих повідомлень і помилок по кожному датчику, а наприкінці — підсумок.

## Налаштування

* `sensors.json` — датчики (`id`, `type`, `unit`, `interval_ms`, координати), камера, тривалість.
* Змінні оточення (або файл `.env` поруч, див. `.env.example`) перекривають конфіг:
  `TARGET_URL`, `API_KEY`, `DURATION_SEC`, `CAMERA_ENABLED`, `INTERVAL_<ID>` (напр. `INTERVAL_TEMP_LVIV_01=20`).
* Інтервал поза 20–100 мс — емулятор відмовиться стартувати.

## Запуск без Docker

```powershell
cd emulator
python -m venv D:\cloud\venvs\lab3          # віртуальне середовище на диску D
D:\cloud\venvs\lab3\Scripts\pip install --no-cache-dir -r requirements.txt
D:\cloud\venvs\lab3\Scripts\python emulator.py --duration 300
```

## Запуск у Docker

```powershell
docker build -t sensor-emulator emulator
docker run --rm --env-file emulator/.env sensor-emulator --duration 300
```

## Перевірка без хмари

```powershell
# вікно 1 — локальний приймач (імітує API Gateway: x-api-key, валідація, 202/400)
python emulator\local_receiver.py
# вікно 2
$env:TARGET_URL="http://localhost:8080"; $env:API_KEY="local-key"; $env:CAMERA_ENABLED="true"
python emulator\emulator.py --duration 30
python emulator\emulator.py --send-invalid    # очікуємо 400
```

## Демонстраційні режими

| Прапорець | Що робить |
|---|---|
| `--send-invalid` | надсилає повідомлення без `location` і з невідомим типом → `400` |
| `--send-poison` | повідомлення з датою `2026-02-30…` — шлюз приймає (`202`), а функція не може обробити → через 3 спроби DLQ |
