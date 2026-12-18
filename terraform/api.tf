# =====================================================================
# API Gateway (REST API) — публічна точка входу
#   POST /measurements                -> напряму в SQS (без функції), 202 + message_id
#   GET  /sensors/{sensor_id}/history -> Lambda history
#   GET  /stats                       -> Lambda history (зведення вмісту БД)
#   POST /uploads                     -> Lambda presign (бонус 7)
# Ключ доступу — нативний API key REST API у заголовку x-api-key.
# Валідація тіла — JSON Schema моделі + request validator -> 400 з описом помилки.
# =====================================================================

resource "aws_api_gateway_rest_api" "api" {
  name        = "${var.project}-api"
  description = "Sensor telemetry ingest and history"
  endpoint_configuration {
    types = ["REGIONAL"]
  }
}

resource "aws_api_gateway_model" "measurement" {
  rest_api_id  = aws_api_gateway_rest_api.api.id
  name         = "Measurement"
  content_type = "application/json"
  schema       = file("${path.module}/schemas/measurement.schema.json")
}

resource "aws_api_gateway_request_validator" "body" {
  rest_api_id           = aws_api_gateway_rest_api.api.id
  name                  = "validate-body"
  validate_request_body = true
}

resource "aws_api_gateway_request_validator" "params" {
  rest_api_id                 = aws_api_gateway_rest_api.api.id
  name                        = "validate-params"
  validate_request_parameters = true
}

# Відповідь 400 з причиною (замість стандартного "Invalid request body")
resource "aws_api_gateway_gateway_response" "bad_body" {
  rest_api_id   = aws_api_gateway_rest_api.api.id
  response_type = "BAD_REQUEST_BODY"
  status_code   = "400"
  response_templates = {
    "application/json" = "{\"error\": \"validation failed\", \"details\": \"$context.error.validationErrorString\"}"
  }
}

resource "aws_api_gateway_gateway_response" "forbidden" {
  rest_api_id   = aws_api_gateway_rest_api.api.id
  response_type = "INVALID_API_KEY"
  status_code   = "403"
  response_templates = {
    "application/json" = "{\"error\": \"missing or invalid x-api-key\"}"
  }
}

# ---------------------------------------------------------------- POST /measurements -> SQS
data "aws_iam_policy_document" "apigw_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["apigateway.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "apigw_sqs" {
  name               = "${var.project}-apigw-sqs"
  assume_role_policy = data.aws_iam_policy_document.apigw_assume.json
}

resource "aws_iam_role_policy" "apigw_sqs" {
  name = "send-to-queue"
  role = aws_iam_role.apigw_sqs.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "sqs:SendMessage"
      Resource = aws_sqs_queue.measurements.arn
    }]
  })
}

resource "aws_api_gateway_resource" "measurements" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  parent_id   = aws_api_gateway_rest_api.api.root_resource_id
  path_part   = "measurements"
}

resource "aws_api_gateway_method" "post_measurement" {
  rest_api_id          = aws_api_gateway_rest_api.api.id
  resource_id          = aws_api_gateway_resource.measurements.id
  http_method          = "POST"
  authorization        = "NONE"
  api_key_required     = true
  request_validator_id = aws_api_gateway_request_validator.body.id
  request_models       = { "application/json" = aws_api_gateway_model.measurement.name }
}

resource "aws_api_gateway_integration" "sqs" {
  rest_api_id             = aws_api_gateway_rest_api.api.id
  resource_id             = aws_api_gateway_resource.measurements.id
  http_method             = aws_api_gateway_method.post_measurement.http_method
  type                    = "AWS"
  integration_http_method = "POST"
  uri                     = "arn:aws:apigateway:${var.aws_region}:sqs:path/${data.aws_caller_identity.current.account_id}/${aws_sqs_queue.measurements.name}"
  credentials             = aws_iam_role.apigw_sqs.arn
  passthrough_behavior    = "NEVER" # лише application/json, інакше 415

  request_parameters = {
    "integration.request.header.Content-Type" = "'application/x-www-form-urlencoded'"
    "integration.request.header.Accept"       = "'application/json'"
  }

  # Тіло запиту кладемо в чергу як є — шлюз дані НЕ обробляє.
  # sensor_type дублюємо в атрибут повідомлення (для фільтрації/маршрутизації в майбутньому).
  request_templates = {
    "application/json" = "Action=SendMessage&MessageBody=$util.urlEncode($input.body)&MessageAttribute.1.Name=sensor_type&MessageAttribute.1.Value.DataType=String&MessageAttribute.1.Value.StringValue=$util.urlEncode($input.path('$.sensor_type'))"
  }
}

resource "aws_api_gateway_method_response" "accepted" {
  rest_api_id     = aws_api_gateway_rest_api.api.id
  resource_id     = aws_api_gateway_resource.measurements.id
  http_method     = aws_api_gateway_method.post_measurement.http_method
  status_code     = "202"
  response_models = { "application/json" = "Empty" }
}

resource "aws_api_gateway_method_response" "queue_error" {
  rest_api_id     = aws_api_gateway_rest_api.api.id
  resource_id     = aws_api_gateway_resource.measurements.id
  http_method     = aws_api_gateway_method.post_measurement.http_method
  status_code     = "502"
  response_models = { "application/json" = "Error" }
}

resource "aws_api_gateway_integration_response" "accepted" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  resource_id = aws_api_gateway_resource.measurements.id
  http_method = aws_api_gateway_method.post_measurement.http_method
  status_code = aws_api_gateway_method_response.accepted.status_code
  response_templates = {
    "application/json" = "{\"message_id\": \"$input.path('$.SendMessageResponse.SendMessageResult.MessageId')\", \"status\": \"queued\"}"
  }
  depends_on = [aws_api_gateway_integration.sqs]
}

resource "aws_api_gateway_integration_response" "queue_error" {
  rest_api_id       = aws_api_gateway_rest_api.api.id
  resource_id       = aws_api_gateway_resource.measurements.id
  http_method       = aws_api_gateway_method.post_measurement.http_method
  status_code       = aws_api_gateway_method_response.queue_error.status_code
  selection_pattern = "[45]\\d{2}"
  response_templates = {
    "application/json" = "{\"error\": \"queue unavailable\"}"
  }
  depends_on = [aws_api_gateway_integration.sqs]
}

# ---------------------------------------------------------------- GET /sensors/{sensor_id}/history
resource "aws_api_gateway_resource" "sensors" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  parent_id   = aws_api_gateway_rest_api.api.root_resource_id
  path_part   = "sensors"
}

resource "aws_api_gateway_resource" "sensor_id" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  parent_id   = aws_api_gateway_resource.sensors.id
  path_part   = "{sensor_id}"
}

resource "aws_api_gateway_resource" "history" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  parent_id   = aws_api_gateway_resource.sensor_id.id
  path_part   = "history"
}

resource "aws_api_gateway_method" "get_history" {
  rest_api_id          = aws_api_gateway_rest_api.api.id
  resource_id          = aws_api_gateway_resource.history.id
  http_method          = "GET"
  authorization        = "NONE"
  api_key_required     = true
  request_validator_id = aws_api_gateway_request_validator.params.id
  request_parameters = {
    "method.request.path.sensor_id"   = true
    "method.request.querystring.from"   = false
    "method.request.querystring.to"     = false
    "method.request.querystring.limit"  = false
    "method.request.querystring.source" = false
  }
}

resource "aws_api_gateway_integration" "history" {
  rest_api_id             = aws_api_gateway_rest_api.api.id
  resource_id             = aws_api_gateway_resource.history.id
  http_method             = aws_api_gateway_method.get_history.http_method
  type                    = "AWS_PROXY"
  integration_http_method = "POST"
  uri                     = aws_lambda_function.fn["history"].invoke_arn
}

# ---------------------------------------------------------------- GET /stats (зведення вмісту БД)
resource "aws_api_gateway_resource" "stats" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  parent_id   = aws_api_gateway_rest_api.api.root_resource_id
  path_part   = "stats"
}

resource "aws_api_gateway_method" "get_stats" {
  rest_api_id      = aws_api_gateway_rest_api.api.id
  resource_id      = aws_api_gateway_resource.stats.id
  http_method      = "GET"
  authorization    = "NONE"
  api_key_required = true
}

resource "aws_api_gateway_integration" "stats" {
  rest_api_id             = aws_api_gateway_rest_api.api.id
  resource_id             = aws_api_gateway_resource.stats.id
  http_method             = aws_api_gateway_method.get_stats.http_method
  type                    = "AWS_PROXY"
  integration_http_method = "POST"
  uri                     = aws_lambda_function.fn["history"].invoke_arn
}

# ---------------------------------------------------------------- POST /uploads (бонус 7)
resource "aws_api_gateway_resource" "uploads" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  parent_id   = aws_api_gateway_rest_api.api.root_resource_id
  path_part   = "uploads"
}

resource "aws_api_gateway_method" "post_upload" {
  rest_api_id      = aws_api_gateway_rest_api.api.id
  resource_id      = aws_api_gateway_resource.uploads.id
  http_method      = "POST"
  authorization    = "NONE"
  api_key_required = true
}

resource "aws_api_gateway_integration" "presign" {
  rest_api_id             = aws_api_gateway_rest_api.api.id
  resource_id             = aws_api_gateway_resource.uploads.id
  http_method             = aws_api_gateway_method.post_upload.http_method
  type                    = "AWS_PROXY"
  integration_http_method = "POST"
  uri                     = aws_lambda_function.fn["presign"].invoke_arn
}

resource "aws_lambda_permission" "apigw" {
  for_each      = toset(["history", "presign"])
  statement_id  = "AllowApiGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.fn[each.key].function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_api_gateway_rest_api.api.execution_arn}/*/*"
}

# ---------------------------------------------------------------- deployment, stage, API key
resource "aws_api_gateway_deployment" "api" {
  rest_api_id = aws_api_gateway_rest_api.api.id

  triggers = {
    redeploy = sha1(jsonencode([
      aws_api_gateway_model.measurement.schema,
      aws_api_gateway_method.post_measurement,
      aws_api_gateway_integration.sqs,
      aws_api_gateway_integration_response.accepted,
      aws_api_gateway_integration_response.queue_error,
      aws_api_gateway_method.get_history,
      aws_api_gateway_integration.history,
      aws_api_gateway_method.get_stats,
      aws_api_gateway_integration.stats,
      aws_api_gateway_method.post_upload,
      aws_api_gateway_integration.presign,
      aws_api_gateway_gateway_response.bad_body,
      aws_api_gateway_gateway_response.forbidden,
    ]))
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_api_gateway_stage" "v1" {
  rest_api_id   = aws_api_gateway_rest_api.api.id
  deployment_id = aws_api_gateway_deployment.api.id
  stage_name    = "v1"
}

resource "aws_api_gateway_method_settings" "all" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  stage_name  = aws_api_gateway_stage.v1.stage_name
  method_path = "*/*"
  settings {
    metrics_enabled        = true
    throttling_rate_limit  = var.api_rate_limit
    throttling_burst_limit = var.api_rate_limit * 2
  }
}

resource "aws_api_gateway_api_key" "emulator" {
  name = "${var.project}-emulator-key"
}

resource "aws_api_gateway_usage_plan" "emulator" {
  name = "${var.project}-emulator"
  api_stages {
    api_id = aws_api_gateway_rest_api.api.id
    stage  = aws_api_gateway_stage.v1.stage_name
  }
  throttle_settings {
    rate_limit  = var.api_rate_limit
    burst_limit = var.api_rate_limit * 2
  }
}

resource "aws_api_gateway_usage_plan_key" "emulator" {
  key_id        = aws_api_gateway_api_key.emulator.id
  key_type      = "API_KEY"
  usage_plan_id = aws_api_gateway_usage_plan.emulator.id
}
