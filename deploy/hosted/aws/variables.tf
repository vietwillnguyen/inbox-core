# --- where and what --------------------------------------------------------

variable "region" {
  description = "AWS region for everything regional here. The owner's account allows regional resources in ap-southeast-2 only."
  type        = string
  default     = "ap-southeast-2"

  validation {
    condition     = var.region == "ap-southeast-2"
    error_message = "every regional resource must be in ap-southeast-2 (CLAUDE.md): the account allows no other region."
  }
}

variable "name" {
  description = "Name prefix for every resource, and the project tag."
  type        = string
  default     = "inbox-core-hosted"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,30}$", var.name))
    error_message = "name must be 2-31 lowercase letters, digits or hyphens, starting with a letter."
  }
}

variable "instance_type" {
  description = "EC2 instance type. The shared Chatwoot, the gateway and the proxy take about 1.9 GB and each client about 280 MB: about 3 clients fit on 4 GB (t4g.medium) and about 15 on 8 GB, planned as 10. Must match architecture."
  type        = string
  default     = "t4g.large"
}

variable "architecture" {
  description = "CPU architecture of the instance type and the Ubuntu image: arm64 (Graviton, t4g) or amd64 (t3)."
  type        = string
  default     = "arm64"

  validation {
    condition     = contains(["arm64", "amd64"], var.architecture)
    error_message = "architecture must be arm64 or amd64."
  }
}

variable "cpu_credits" {
  description = "Burstable CPU credit mode: standard (throttled to baseline when the credits run out, never billed extra) or unlimited (a sustained load above baseline is billed)."
  type        = string
  default     = "standard"

  validation {
    condition     = contains(["unlimited", "standard"], var.cpu_credits)
    error_message = "cpu_credits must be unlimited or standard."
  }
}

variable "ami_ssm_parameter" {
  description = "Public SSM parameter holding the image ID. Empty: Canonical's Ubuntu 24.04 LTS for the architecture."
  type        = string
  default     = ""
}

variable "root_volume_size_gb" {
  description = "Size of the encrypted gp3 root volume. Images take about 6 GB, and each client's data and logs grow."
  type        = number
  default     = 60

  validation {
    condition     = var.root_volume_size_gb >= 30 && var.root_volume_size_gb <= 500
    error_message = "root_volume_size_gb must be between 30 and 500."
  }
}

variable "vpc_cidr" {
  description = "CIDR of the host's own VPC (one public subnet, no inbound rules anywhere)."
  type        = string
  default     = "10.43.0.0/24"

  validation {
    condition     = can(cidrhost(var.vpc_cidr, 0))
    error_message = "vpc_cidr must be a CIDR block."
  }
}

# --- what the first boot is told: where to read settings, nothing else ----------
# These five values and the interval are the whole of the user data. A client, a
# mode, a model key or a client's host name is never among them: they live in the
# client repository and in Parameter Store, so adding a client changes nothing here.

variable "repository_url" {
  description = "Public git URL the host clones and polls for release tags. No credentials: it must be public."
  type        = string
  default     = "https://github.com/vietwillnguyen/inbox-core.git"

  validation {
    condition     = can(regex("^https://", var.repository_url))
    error_message = "repository_url must be an https URL."
  }
}

variable "tag_pattern" {
  description = "Git glob of the release tags the host rolls out, client by client."
  type        = string
  default     = "hosted-v*"

  validation {
    condition     = can(regex("^[A-Za-z0-9._*?-]+$", var.tag_pattern))
    error_message = "tag_pattern must be a tag glob such as hosted-v*."
  }
}

variable "parameter_prefix" {
  description = "The Parameter Store prefix every setting and secret of the stack is under: host/ (settings), installation/ (Meta, Google, the mail sender, the tunnel), clients/<name>/ (a client's model key). The instance role reads this prefix and no other parameter."
  type        = string
  default     = "/inbox-core/hosted"

  validation {
    condition     = can(regex("^/[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$", var.parameter_prefix))
    error_message = "parameter_prefix must be a path such as /inbox-core/hosted, with no trailing slash."
  }
}

variable "client_repository" {
  description = "The private git repository of client folders (clients/<name>/ with client.toml, knowledge and hosting.toml), as an ssh URL the read-only deploy key opens."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9._~:/@%+-]+$", var.client_repository))
    error_message = "client_repository must be a plain git URL."
  }
}

variable "client_key_parameter" {
  description = "The SecureString parameter holding the read-only deploy key of client_repository. Empty: $${parameter_prefix}/client-repo-deploy-key. Create it by hand."
  type        = string
  default     = ""
}

variable "deploy_interval" {
  description = "How often the host looks for a new client, change or release, in systemd's time syntax."
  type        = string
  default     = "5min"

  validation {
    condition     = can(regex("^[0-9]+(s|min|h)$", var.deploy_interval))
    error_message = "deploy_interval must look like 30s, 5min or 1h."
  }
}

# --- host names ------------------------------------------------------------------

variable "chat_host" {
  description = "The shared Chatwoot's host name, which every client's people sign in to."
  type        = string

  validation {
    condition     = can(regex("^([a-z0-9][a-z0-9-]*\\.)+[a-z]{2,}$", var.chat_host))
    error_message = "chat_host must be a lowercase host name."
  }
}

variable "client_domain" {
  description = "The wildcard's parent: every client's tab is one name under it (<name>.<client_domain>), served by one wildcard DNS record and one wildcard tunnel rule, so a client's host name needs no DNS change. A name two labels below the zone needs a certificate that covers it (Cloudflare's Advanced Certificate Manager); one label below the zone is covered by the free one, so set this to the zone itself (example.com) unless you have that certificate."
  type        = string

  validation {
    condition     = can(regex("^([a-z0-9][a-z0-9-]*\\.)+[a-z]{2,}$", var.client_domain))
    error_message = "client_domain must be a lowercase host name."
  }
}

variable "host_settings" {
  description = "Non-secret host settings written to $${parameter_prefix}/host/<NAME> once (their values are yours afterwards, changed in Parameter Store): PRODUCT_NAME, PRODUCT_LOGO_URL, BRAND_URL, SUPER_ADMIN_EMAIL, LIST_BRANCH and so on (docs/hosted.md). DOMAIN, CHAT_HOST and BACKUP_BUCKET are always written, from client_domain, chat_host and the backup bucket. ALERT_URL, the webhook VN Labs reads outcomes and host alerts on, is a secret: alert_url writes it."
  type        = map(string)
  default     = {}

  validation {
    condition     = alltrue([for key in keys(var.host_settings) : can(regex("^[A-Z][A-Z0-9_]*$", key)) && !contains(["DOMAIN", "CHAT_HOST", "BACKUP_BUCKET", "TUNNEL", "ALERT_URL"], key)])
    error_message = "host_settings keys are upper-case variable names, other than DOMAIN, CHAT_HOST, BACKUP_BUCKET, TUNNEL and ALERT_URL."
  }
}

variable "alert_url" {
  description = "The Discord webhook VN Labs reads outcomes and host alerts on, written to $${parameter_prefix}/host/ALERT_URL as a SecureString when alert_url_version is set. A secret: export TF_VAR_alert_url for the apply that first writes or replaces it, never terraform.tfvars. It is ephemeral, so it is in no plan and no state; later applies do not need it. A parameter made by hand is taken over by that first apply, never by terraform import, which stores its value in the state."
  type        = string
  default     = ""
  sensitive   = true
  ephemeral   = true

  # The forms the host posts to (deploy/hosted/ops.py).
  validation {
    condition     = var.alert_url == "" || can(regex("^(https://((ptb|canary)\\.)?discord(app)?\\.com/api/webhooks/[0-9]+/[A-Za-z0-9_-]+|discord://[0-9]+/[A-Za-z0-9_-]+/?)$", var.alert_url))
    error_message = "alert_url must be a Discord webhook: https://discord.com/api/webhooks/<id>/<token> or discord://<id>/<token>."
  }
}

variable "alert_url_version" {
  description = "0: Terraform writes no ALERT_URL, and the host sends VN Labs no alert. 1 or more: Terraform writes alert_url. Raise it by one, with TF_VAR_alert_url exported, to replace the webhook. An apply that raised it without the webhook fails and leaves the old one, but Terraform counts that version as written: raise it once more. Going back to 0 deletes the parameter."
  type        = number
  default     = 0

  validation {
    condition     = var.alert_url_version >= 0 && floor(var.alert_url_version) == var.alert_url_version
    error_message = "alert_url_version must be a whole number, 0 or more."
  }
}

# --- cost guard ---------------------------------------------------------------

variable "budget_limit_usd" {
  description = "Monthly AWS budget in US dollars. Mail goes out at 80% and 100% of actual spend and at 100% forecast."
  type        = number
  # t4g.large is about 70 USD a month in ap-southeast-2, with the volume and
  # backups a little more; 100 would mail the 80% alert in a month with spikes.
  default = 120

  validation {
    condition     = var.budget_limit_usd > 0
    error_message = "budget_limit_usd must be positive."
  }
}

variable "budget_email" {
  description = "Address the budget alerts go to. Set it in terraform.tfvars, which is never committed."
  type        = string

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.budget_email))
    error_message = "budget_email must be an email address."
  }
}

# --- backups ----------------------------------------------------------------------

variable "backup_retention_days" {
  description = "Days a backup is kept before it expires. With backup_noncurrent_days, the longest a conversation deleted from the stack stays in a backup (about 38 days at the defaults)."
  type        = number
  default     = 30

  validation {
    condition     = var.backup_retention_days >= 1 && var.backup_retention_days <= 365 && floor(var.backup_retention_days) == var.backup_retention_days
    error_message = "backup_retention_days must be a whole number of days from 1 to 365."
  }
}

variable "backup_noncurrent_days" {
  description = "Days an expired or overwritten backup version is kept before it is removed for good: time to notice an instance overwriting its backups."
  type        = number
  default     = 7

  validation {
    condition     = var.backup_noncurrent_days >= 1 && var.backup_noncurrent_days <= 90 && floor(var.backup_noncurrent_days) == var.backup_noncurrent_days
    error_message = "backup_noncurrent_days must be a whole number of days from 1 to 90."
  }
}

# --- the tunnel and DNS records through Cloudflare's API ----------------------------

variable "cloudflare_account_id" {
  description = "Cloudflare account ID, where the tunnel is made."
  type        = string
}

variable "cloudflare_zone_id" {
  description = "Cloudflare zone ID of the domain the chat host and client_domain are under."
  type        = string
}

variable "cloudflare_api_token" {
  description = "Cloudflare API token. Leave it unset and export CLOUDFLARE_API_TOKEN at apply time instead, so the token is never in terraform.tfvars or a repository."
  type        = string
  default     = null
  sensitive   = true
}
