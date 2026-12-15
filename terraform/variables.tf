variable "aws_region" {
  type    = string
  default = "eu-central-1"
}

variable "project" {
  description = "Префікс імен ресурсів"
  type        = string
  default     = "sensors"
}

variable "max_receive_count" {
  description = "Скільки разів повідомлення пробують обробити, перш ніж перенести в DLQ"
  type        = number
  default     = 3
}

variable "processor_max_concurrency" {
  description = "Максимум одночасних екземплярів обробника (обмежує навантаження на БД)"
  type        = number
  default     = 5
}

variable "api_rate_limit" {
  description = "Ліміт запитів/с для API-ключа (3 датчики по 20 мс = 150 запитів/с)"
  type        = number
  default     = 300
}

variable "db_engine_version" {
  description = "Точна версія Aurora PostgreSQL (наприклад \"16.8\"). null = остання доступна 16.x"
  type        = string
  default     = null
}
