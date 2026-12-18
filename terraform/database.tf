# =====================================================================
# Реляційне сховище: RDS PostgreSQL 16 у приватних підмережах
# (Aurora на безкоштовному плані AWS доступна лише в express-конфігурації поза VPC,
#  тому використовуємо звичайний RDS — як у лабораторних 1–2)
# =====================================================================

# Пароль генерує Terraform: його немає ні в репозиторії, ні в tfvars,
# він зберігається лише в terraform.tfstate (у .gitignore) і в змінних функцій.
resource "random_password" "db" {
  length           = 32
  special          = true
  override_special = "!#$%^&*()-_=+[]{}<>:?" # RDS не дозволяє / @ " і пробіл
}

resource "aws_db_instance" "db" {
  identifier             = "${var.project}-db"
  engine                 = "postgres"
  engine_version         = "16"
  instance_class         = "db.t3.micro" # входить у безкоштовний рівень
  allocated_storage      = 20
  storage_type           = "gp2"
  storage_encrypted      = true
  db_name                = "telemetry"
  username               = "telemetry_admin"
  password               = random_password.db.result
  db_subnet_group_name   = aws_db_subnet_group.db.name
  vpc_security_group_ids = [aws_security_group.db.id]
  publicly_accessible    = false # доступ лише з функцій у тій самій VPC
  skip_final_snapshot    = true
  apply_immediately      = true
}
