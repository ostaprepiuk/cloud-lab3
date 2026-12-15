# Dead-letter queue (бонус 5)

## Налаштування

`terraform/queue.tf`:

| Параметр | Значення | Навіщо |
|---|---|---|
| Основна черга `redrive_policy.maxReceiveCount` | 3 | після 3-ї невдалої спроби SQS переносить повідомлення в DLQ |
| `deadLetterTargetArn` | `sensors-measurements-dlq` | куди переносити |
| DLQ `message_retention_seconds` | 14 днів (максимум) | є час розібратися |
| DLQ `redrive_allow_policy` | лише з основної черги | ніхто інший не може писати в неї як у DLQ |
| `visibility_timeout_seconds` основної | 180 с | інтервал між спробами (≥ 6 × timeout функції) |
| CloudWatch alarm `sensors-dlq-not-empty` | `ApproximateNumberOfMessagesVisible > 0` | сигнал, що в DLQ щось з'явилось |

Обробник повертає `batchItemFailures` лише для невдалих повідомлень, тож у DLQ потрапляє **саме зіпсоване повідомлення**, а решта батчу обробляється нормально.

## Демонстрація

1. Запустити емулятор (нормальний потік):
   ```powershell
   python emulator\emulator.py --duration 600
   ```
2. В іншому вікні надіслати «отруйне» повідомлення. Воно проходить схему шлюзу (формат дати правильний), але 30 лютого не існує, тож функція не може розібрати дату:
   ```powershell
   python emulator\emulator.py --send-poison
   # poison (очікуємо 202, потім DLQ): HTTP 202 {"message_id": "…", "status": "queued"}
   ```
   Можна й напряму в чергу, минаючи шлюз (тіло — не JSON):
   ```powershell
   aws sqs send-message --queue-url (terraform -chdir=terraform output -raw queue_url) --message-body "not a json"
   ```
3. У логах обробника видно 3 спроби (`receive_count` 1, 2, 3) з інтервалом ~3 хв, а між ними — звичайні батчі інших повідомлень:
   ```
   {"event": "failed", "message_id": "…", "error": "PoisonMessage(\"bad measured_at: '2026-02-30T10:00:00Z'\")", "poison": true, "receive_count": "1", …}
   {"event": "batch", "size": 10, "ok": 10, …}
   ```
4. Приблизно через 9 хв повідомлення в DLQ:
   ```powershell
   $DLQ = terraform -chdir=terraform output -raw dlq_url
   aws sqs get-queue-attributes --queue-url $DLQ --attribute-names ApproximateNumberOfMessages
   aws sqs receive-message --queue-url $DLQ --attribute-names All --message-attribute-names All --visibility-timeout 0
   ```
   В історії `poison-demo` записів немає, а лічильники інших датчиків ростуть далі.

> ⟨заповнити: скріншот логів і виводу receive-message⟩

## Хто і як розбирає DLQ

* **Хто:** черговий інженер / власник сервісу обробки. Повідомлення в DLQ — це дані, які **не потрапили** в історію, тобто втрачені для користувача, доки їх не розберуть.
* **Як дізнається:** CloudWatch alarm `sensors-dlq-not-empty` (у реальному сервісі з SNS → email/Slack).
* **Що робить:**
  1. дивиться тіло й атрибути (`receive-message`) і лог помилки за `message_id`;
  2. класифікує:
     * **баг в обробнику** (наприклад, нова одиниця `mbar`) — виправити код і задеплоїти, потім **redrive**: повернути повідомлення в основну чергу (у консолі SQS «Start DLQ redrive» або `aws sqs start-message-move-task --source-arn <dlq-arn>`); ідемпотентність гарантує, що повтор не створить дублів;
     * **сміттєві дані від датчика** — з'ясувати з власником датчика, виправити прошивку або валідацію на шлюзі; повідомлення видалити (`purge-queue` або `delete-message`);
     * **тимчасовий збій**, що тривав довше за 3 спроби (база була недоступна) — просто redrive.
* **Чого не робити:** ставити `maxReceiveCount` дуже великим або взагалі без DLQ. Тоді «отруйне» повідомлення крутиться вічно, марно витрачає виклики Lambda й засмічує логи, а без DLQ ще й зникає після закінчення терміну зберігання.
