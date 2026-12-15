# =====================================================================
# Бонус 6: DynamoDB для сирих даних; бонус 7: S3 для знімків камери
# =====================================================================

resource "aws_dynamodb_table" "raw" {
  name         = "${var.project}-raw-measurements"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "sensor_id"   # partition key
  range_key    = "measured_at" # sort key (ISO 8601 рядок, UTC, мс)

  attribute {
    name = "sensor_id"
    type = "S"
  }
  attribute {
    name = "measured_at"
    type = "S"
  }
}

resource "aws_s3_bucket" "snapshots" {
  bucket_prefix = "${var.project}-snapshots-"
  force_destroy = true # щоб terraform destroy видалив бакет разом зі знімками
}

resource "aws_s3_bucket_public_access_block" "snapshots" {
  bucket                  = aws_s3_bucket.snapshots.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "snapshots" {
  bucket = aws_s3_bucket.snapshots.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "snapshots" {
  bucket = aws_s3_bucket.snapshots.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "snapshots" {
  bucket = aws_s3_bucket.snapshots.id
  rule {
    id     = "expire-snapshots"
    status = "Enabled"
    filter {}
    expiration {
      days = 7
    }
  }
}
