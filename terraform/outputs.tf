output "api_base_url" {
  description = "TARGET_URL для емулятора"
  value       = aws_api_gateway_stage.v1.invoke_url
}

output "ingest_url" {
  value = "${aws_api_gateway_stage.v1.invoke_url}/measurements"
}

output "history_url_example" {
  value = "${aws_api_gateway_stage.v1.invoke_url}/sensors/temp-lviv-01/history?limit=10"
}

output "api_key" {
  description = "Значення x-api-key: terraform output -raw api_key"
  value       = aws_api_gateway_api_key.emulator.value
  sensitive   = true
}

output "queue_url" {
  value = aws_sqs_queue.measurements.url
}

output "dlq_url" {
  value = aws_sqs_queue.dlq.url
}

output "db_cluster_arn" {
  value = aws_rds_cluster.db.arn
}

output "db_secret_arn" {
  value = local.db_secret_arn
}

output "raw_table" {
  value = aws_dynamodb_table.raw.name
}

output "snapshots_bucket" {
  value = aws_s3_bucket.snapshots.bucket
}

output "processor_logs" {
  description = "Команда для перегляду логів обробника в реальному часі"
  value       = "aws logs tail /aws/lambda/${aws_lambda_function.fn["processor"].function_name} --follow --region ${var.aws_region}"
}
