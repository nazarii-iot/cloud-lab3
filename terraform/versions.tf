terraform {
  required_version = ">= 1.6.0, < 2.0.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.7"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }
}

provider "aws" {
  region = "eu-north-1"
  default_tags {
    tags = {
      Project = "cloud-lab3"
    }
  }
}

data "aws_caller_identity" "current" {}

variable "project_name" {
  type    = string
  default = "lab3-iot"
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,23}$", var.project_name)) && !endswith(var.project_name, "-") && !strcontains(var.project_name, "--")
    error_message = "Use 3-24 lowercase letters, digits or hyphens; start with a letter; no trailing or consecutive hyphens."
  }
}

locals {
  name      = var.project_name
  db_name   = "postgres"
  db_user   = "postgres"
}

resource "random_password" "api_key" {
  length  = 40
  special = false
}

resource "random_id" "bucket" {
  byte_length = 4
}
