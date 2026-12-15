# =====================================================================
# Функції Lambda: processor (SQS), history (GET), presign (POST /uploads)
# Усі функції — з одного каталогу ../functions, без сторонніх залежностей
# (boto3 уже є в рантаймі Lambda), тому пакування — звичайний zip.
# =====================================================================

data "archive_file" "functions" {
  type        = "zip"
  source_dir  = "${path.module}/../functions"
  output_path = "${path.module}/.build/functions.zip"
  excludes    = ["__pycache__", "__pycache__/**", "README.md"]
}

locals {
  common_env = {
    DB_CLUSTER_ARN  = aws_rds_cluster.db.arn
    DB_SECRET_ARN   = local.db_secret_arn
    DB_NAME         = aws_rds_cluster.db.database_name
    RAW_TABLE       = aws_dynamodb_table.raw.name
    BLOB_BUCKET     = aws_s3_bucket.snapshots.bucket
    PRESIGN_TTL_SEC = "600"
  }

  functions = {
    processor = { handler = "processor.handler", timeout = 30, memory = 256 }
    history   = { handler = "history.handler", timeout = 28, memory = 256 } # API Gateway чекає до 29 с
    presign   = { handler = "presign.handler", timeout = 10, memory = 128 }
  }
}

# ---------------------------------------------------------------- IAM (окрема роль на функцію — мінімум прав)
data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "fn" {
  for_each           = local.functions
  name               = "${var.project}-${each.key}-role"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

resource "aws_iam_role_policy_attachment" "logs" {
  for_each   = local.functions
  role       = aws_iam_role.fn[each.key].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "db_access" {
  statement {
    actions   = ["rds-data:ExecuteStatement", "rds-data:BatchExecuteStatement"]
    resources = [aws_rds_cluster.db.arn]
  }
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [local.db_secret_arn]
  }
}

data "aws_iam_policy_document" "processor" {
  source_policy_documents = [data.aws_iam_policy_document.db_access.json]
  statement {
    actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ChangeMessageVisibility"]
    resources = [aws_sqs_queue.measurements.arn]
  }
  statement {
    actions   = ["dynamodb:PutItem"]
    resources = [aws_dynamodb_table.raw.arn]
  }
}

data "aws_iam_policy_document" "history" {
  source_policy_documents = [data.aws_iam_policy_document.db_access.json]
  statement {
    actions   = ["dynamodb:Query"]
    resources = [aws_dynamodb_table.raw.arn]
  }
  statement {
    actions   = ["s3:GetObject"] # для presigned GET знімків камери
    resources = ["${aws_s3_bucket.snapshots.arn}/*"]
  }
}

data "aws_iam_policy_document" "presign" {
  statement {
    actions   = ["s3:PutObject"] # presigned PUT підписується правами цієї ролі
    resources = ["${aws_s3_bucket.snapshots.arn}/camera/*"]
  }
}

resource "aws_iam_role_policy" "fn" {
  for_each = {
    processor = data.aws_iam_policy_document.processor.json
    history   = data.aws_iam_policy_document.history.json
    presign   = data.aws_iam_policy_document.presign.json
  }
  name   = "${var.project}-${each.key}"
  role   = aws_iam_role.fn[each.key].id
  policy = each.value
}

# ---------------------------------------------------------------- functions
resource "aws_cloudwatch_log_group" "fn" {
  for_each          = local.functions
  name              = "/aws/lambda/${var.project}-${each.key}"
  retention_in_days = 7
}

resource "aws_lambda_function" "fn" {
  for_each         = local.functions
  function_name    = "${var.project}-${each.key}"
  role             = aws_iam_role.fn[each.key].arn
  runtime          = "python3.12"
  architectures    = ["arm64"] # Graviton: дешевше за x86 при тій самій швидкодії
  handler          = each.value.handler
  timeout          = each.value.timeout
  memory_size      = each.value.memory
  filename         = data.archive_file.functions.output_path
  source_code_hash = data.archive_file.functions.output_base64sha256

  environment {
    variables = local.common_env
  }

  depends_on = [aws_cloudwatch_log_group.fn, aws_iam_role_policy_attachment.logs]
}

# ---------------------------------------------------------------- SQS -> processor
resource "aws_lambda_event_source_mapping" "processor" {
  event_source_arn                   = aws_sqs_queue.measurements.arn
  function_name                      = aws_lambda_function.fn["processor"].arn
  batch_size                         = 10 # до 10 повідомлень за один виклик
  maximum_batching_window_in_seconds = 1  # або чекаємо до 1 с, щоб набрати батч
  function_response_types            = ["ReportBatchItemFailures"]

  # Не більше N одночасних обробників — захищає БД від шторму паралельних запитів
  scaling_config {
    maximum_concurrency = var.processor_max_concurrency
  }

  depends_on = [aws_iam_role_policy.fn]
}
