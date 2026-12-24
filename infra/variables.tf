variable "region" {
  description = "AWS region for every resource."
  type        = string
  default     = "eu-central-1"
}

variable "allowed_cidr" {
  description = "The one CIDR allowed to reach the API load balancer (for example your own address as a /32). No default on purpose."
  type        = string

  validation {
    condition     = length(trimspace(var.allowed_cidr)) > 0 && !contains(["0.0.0.0/0", "::/0"], trimspace(var.allowed_cidr)) && can(cidrnetmask(var.allowed_cidr))
    error_message = "allowed_cidr must be a valid IPv4 CIDR and must not be empty, 0.0.0.0/0 or ::/0."
  }
}

variable "visibility_timeout_seconds" {
  description = "SQS visibility timeout. Must be at least the worst-case processing time: timeout_s * (retries + 1) * candidates + 30, from the measured p99. No default."
  type        = number

  validation {
    condition     = var.visibility_timeout_seconds == floor(var.visibility_timeout_seconds) && var.visibility_timeout_seconds >= 30
    error_message = "visibility_timeout_seconds must be an integer of at least 30."
  }
}

variable "p99_processing_s" {
  description = "Measured p99 processing time of one request, in seconds. The worker refuses to start without it. No default."
  type        = number
}

variable "spend_cap_usd" {
  description = "Hard model-spend cap enforced by the Postgres ledger. No default."
  type        = number
}

variable "budget_usd" {
  description = "Monthly AWS Budget limit in USD. A warning only, it stops nothing. No default."
  type        = number
}

variable "alert_email" {
  description = "Address for budget notifications. No default."
  type        = string
}

variable "bedrock_model_ids" {
  description = "Bedrock model ids the worker may invoke. No wildcards."
  type        = list(string)

  validation {
    condition     = length(var.bedrock_model_ids) > 0 && alltrue([for m in var.bedrock_model_ids : !strcontains(m, "*")])
    error_message = "List at least one model id, without wildcards."
  }
}

variable "assets_manifest_sha256" {
  description = "SHA-256 of the MANIFEST.json printed by `pack-assets`. The worker loads only files that match it. No default."
  type        = string

  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.assets_manifest_sha256))
    error_message = "assets_manifest_sha256 must be 64 lowercase hex characters."
  }
}

variable "catalogue_group" {
  description = "Generated catalogue group packed with the model files: A or C. The other groups are held out."
  type        = string
  default     = "A"

  validation {
    condition     = contains(["A", "C"], var.catalogue_group)
    error_message = "catalogue_group must be A or C."
  }
}

variable "image_tag" {
  description = "Tag of the order-voice image in ECR."
  type        = string
  default     = "dev"
}

variable "worker_max" {
  description = "Maximum worker tasks."
  type        = number
  default     = 2
}

variable "worker_cpu" {
  type    = number
  default = 1024
}

variable "worker_memory" {
  type    = number
  default = 4096
}

variable "api_cpu" {
  type    = number
  default = 256
}

variable "api_memory" {
  type    = number
  default = 512
}

variable "mlflow_cpu" {
  type    = number
  default = 512
}

variable "mlflow_memory" {
  type    = number
  default = 1024
}

variable "mlflow_image" {
  description = "MLflow server image. Pin a tag you have checked."
  type        = string
  default     = "ghcr.io/mlflow/mlflow:v2.16.2"
}
