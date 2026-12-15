# =====================================================================
# Реляційне сховище: Aurora PostgreSQL Serverless v2 + RDS Data API
# =====================================================================

# Остання доступна версія PostgreSQL 16 в регіоні (автопауза потребує 16.3+)
data "aws_rds_engine_version" "pg16" {
  engine  = "aurora-postgresql"
  version = "16"
  latest  = true

  filter {
    name   = "engine-mode"
    values = ["provisioned"]
  }
}

locals {
  db_engine_version = coalesce(var.db_engine_version, data.aws_rds_engine_version.pg16.version_actual)
}

resource "aws_rds_cluster" "db" {
  cluster_identifier = "${var.project}-db"
  engine             = "aurora-postgresql"
  engine_mode        = "provisioned"
  engine_version     = local.db_engine_version
  database_name      = "telemetry"
  master_username    = "telemetry_admin"

  # Пароль генерує і зберігає AWS Secrets Manager — у репозиторії та tfvars його немає
  manage_master_user_password = true

  # RDS Data API: SQL через HTTPS з IAM-авторизацією, без пулу з'єднань у функціях
  enable_http_endpoint = true

  db_subnet_group_name   = aws_db_subnet_group.db.name
  vpc_security_group_ids = [aws_security_group.db.id]
  storage_encrypted      = true
  skip_final_snapshot    = true
  deletion_protection    = false

  lifecycle {
    precondition {
      condition     = !strcontains(local.db_engine_version, "limitless")
      error_message = "Потрібна звичайна (не Limitless) версія Aurora PostgreSQL 16; задайте var.db_engine_version."
    }
  }

  serverlessv2_scaling_configuration {
    min_capacity             = 0   # без навантаження база "засинає" і не тарифікується за ACU
    max_capacity             = 2
    seconds_until_auto_pause = 300 # 5 хв простою -> пауза
  }
}

resource "aws_rds_cluster_instance" "db" {
  identifier         = "${var.project}-db-1"
  cluster_identifier = aws_rds_cluster.db.id
  instance_class     = "db.serverless"
  engine             = aws_rds_cluster.db.engine
  engine_version     = aws_rds_cluster.db.engine_version
}

locals {
  db_secret_arn = aws_rds_cluster.db.master_user_secret[0].secret_arn
}
