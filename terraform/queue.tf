# =====================================================================
# Черги SQS: основна + dead-letter (бонус 5)
# =====================================================================

resource "aws_sqs_queue" "dlq" {
  name                      = "${var.project}-measurements-dlq"
  message_retention_seconds = 1209600 # 14 днів — час, щоб людина розібралась
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue" "measurements" {
  name                       = "${var.project}-measurements"
  message_retention_seconds  = 86400 # 1 доба
  visibility_timeout_seconds = 180   # >= 6 x timeout функції (30 с), як радить AWS
  receive_wait_time_seconds  = 20    # long polling
  sqs_managed_sse_enabled    = true

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dlq.arn
    maxReceiveCount     = var.max_receive_count # 3 невдалі спроби -> DLQ
  })
}

resource "aws_sqs_queue_redrive_allow_policy" "dlq" {
  queue_url = aws_sqs_queue.dlq.id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.measurements.arn]
  })
}

# Сповіщення в консолі/на дашборді: у DLQ з'явилось хоча б одне повідомлення
resource "aws_cloudwatch_metric_alarm" "dlq_not_empty" {
  alarm_name          = "${var.project}-dlq-not-empty"
  alarm_description   = "Messages in DLQ: processing failed 3 times, needs manual review"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.dlq.name }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}
