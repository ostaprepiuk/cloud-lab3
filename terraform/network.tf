# Мережа потрібна лише самій базі даних (Aurora живе у VPC).
# Функції працюють з базою через RDS Data API (HTTPS), тому у VPC їх не розміщуємо:
# не потрібні NAT Gateway, VPC endpoints і ENI для кожного екземпляра Lambda.

data "aws_availability_zones" "available" {
  state = "available"
}

resource "aws_vpc" "db" {
  cidr_block           = "10.30.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = "${var.project}-db-vpc" }
}

resource "aws_subnet" "db" {
  count             = 2
  vpc_id            = aws_vpc.db.id
  cidr_block        = cidrsubnet(aws_vpc.db.cidr_block, 8, count.index)
  availability_zone = data.aws_availability_zones.available.names[count.index]
  tags              = { Name = "${var.project}-db-${count.index}" }
}

resource "aws_db_subnet_group" "db" {
  name       = "${var.project}-db"
  subnet_ids = aws_subnet.db[*].id
}

# Жодних вхідних правил: до бази немає мережевого доступу ззовні, лише Data API.
resource "aws_security_group" "db" {
  name        = "${var.project}-db-sg"
  description = "Aurora: no inbound network access, Data API only"
  vpc_id      = aws_vpc.db.id
}
