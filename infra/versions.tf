# order-voice AWS stack. VALIDATED, NOT APPLIED: `terraform fmt -check` and `validate` pass
# (2026-12-17, Terraform 1.9.8, AWS provider 5.100.0); `plan` and `apply` were never run. No state
# is shared: local state only, which the .gitignore keeps out of git.
terraform {
  required_version = ">= 1.6.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.60"
    }
  }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project = "order-voice"
    }
  }
}
