terraform {
  required_version = ">= 1.5"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.81, < 7.0" # 5.81+ дозволяє min_capacity = 0 (автопауза Aurora Serverless v2)
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.4"
    }
  }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project = var.project
      Lab     = "cloud-lab3"
    }
  }
}

data "aws_caller_identity" "current" {}
