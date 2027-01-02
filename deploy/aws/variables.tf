# --- where and what --------------------------------------------------------

variable "region" {
  description = "AWS region for everything regional in this configuration. The owner's account allows regional resources only in ap-southeast-2."
  type        = string
  default     = "ap-southeast-2"
}

variable "name" {
  description = "Name prefix for every resource, and the project tag."
  type        = string
  default     = "inbox-core-demo"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,30}$", var.name))
    error_message = "name must be 2-31 lowercase letters, digits or hyphens, starting with a letter."
  }
}

variable "instance_type" {
  description = "EC2 instance type. The bundle uses about 2 GiB; 4 GB leaves room for builds. Must match architecture."
  type        = string
  default     = "t4g.medium"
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
  description = "Size of the encrypted gp3 root volume. Images take about 6 GB."
  type        = number
  default     = 30

  validation {
    condition     = var.root_volume_size_gb >= 20 && var.root_volume_size_gb <= 200
    error_message = "root_volume_size_gb must be between 20 and 200."
  }
}

variable "vpc_cidr" {
  description = "CIDR of the demo's own VPC (one public subnet, no inbound rules anywhere)."
  type        = string
  default     = "10.42.0.0/24"

  validation {
    condition     = can(cidrhost(var.vpc_cidr, 0))
    error_message = "vpc_cidr must be a CIDR block."
  }
}

# --- what the host deploys -------------------------------------------------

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
  description = "Git glob of the release tags the host deploys."
  type        = string
  default     = "demo-v*"

  validation {
    condition     = can(regex("^[A-Za-z0-9._*/-]+$", var.tag_pattern))
    error_message = "tag_pattern may contain letters, digits, . _ - / and *."
  }
}

variable "initial_tag" {
  description = "The release tag a fresh instance starts at (it must exist and contain deploy/gitops). Read only at first boot; later tags arrive through the timer."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9._/-]+$", var.initial_tag))
    error_message = "initial_tag must be a plain tag name."
  }
}

variable "deploy_interval" {
  description = "How often the host checks for a new tag, in systemd's time syntax."
  type        = string
  default     = "5min"

  validation {
    condition     = can(regex("^[0-9]+(s|min|h)$", var.deploy_interval))
    error_message = "deploy_interval must look like 30s, 5min or 1h."
  }
}

variable "auto_reboot_time" {
  description = "UTC time at which the host reboots after a security update that needs it, or off."
  type        = string
  default     = "04:30"

  validation {
    condition     = var.auto_reboot_time == "off" || can(regex("^[0-2][0-9]:[0-5][0-9]$", var.auto_reboot_time))
    error_message = "auto_reboot_time must be HH:MM or off."
  }
}

variable "demo_client" {
  description = "Another client to run instead of the bundled shop: a public https git repository, the full commit id to take it from (never a branch: a new commit is a deliberate change), the client's directory in it (holding client.toml), and its knowledge file relative to that directory. Optionally a branch to follow: the host then takes the branch's newest commit on every run of the deploy agent, through the smoke test, starting from the commit. null: the bundled shop. This is the first boot's setting: move a running host to another commit with inbox-core-deploy set-client, or follow a branch with inbox-core-deploy follow-client, which keeps the server; changing it here replaces the instance (docs/aws.md)."
  type = object({
    repository = string
    commit     = string
    directory  = string
    knowledge  = optional(string, "knowledge.md")
    branch     = optional(string)
  })
  default = null

  validation {
    condition     = var.demo_client == null || can(regex("^https://[A-Za-z0-9._~:/@%+-]+$", var.demo_client.repository))
    error_message = "demo_client.repository must be a public https git URL."
  }

  validation {
    condition     = var.demo_client == null || can(regex("^[0-9a-f]{40}$", var.demo_client.commit))
    error_message = "demo_client.commit must be a full commit id (40 lowercase hex digits), not a branch or tag."
  }

  validation {
    condition = var.demo_client == null || alltrue([for path in try([var.demo_client.directory, var.demo_client.knowledge], ["/"]) :
      can(regex("^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$", path)) && !can(regex("(^|/)[.]{1,2}(/|$)", path))
    ])
    error_message = "demo_client.directory and demo_client.knowledge must be relative paths of plain names, without . or .. parts."
  }

  validation {
    condition = var.demo_client == null || try(var.demo_client.branch == null, true) || try(
      can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]*(/[A-Za-z0-9_][A-Za-z0-9._-]*)*$", var.demo_client.branch))
      && !strcontains(var.demo_client.branch, "..")
      && !can(regex("([.]|[.]lock)(/|$)", var.demo_client.branch))
      && !contains(["off", "default"], var.demo_client.branch),
    false)
    error_message = "demo_client.branch must be a plain branch name, such as main."
  }
}

# --- the bundle's settings (not secret) -------------------------------------

variable "demo_domain" {
  description = "The visitor page's host name."
  type        = string
  default     = "inbox-core.vnlabs.dev"

  validation {
    condition     = can(regex("^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$", var.demo_domain))
    error_message = "demo_domain must be a lowercase host name."
  }
}

variable "demo_chat_host" {
  description = "Chatwoot's host name. One level below the zone, so Cloudflare's free certificate covers it."
  type        = string
  default     = "inbox-core-chat.vnlabs.dev"

  validation {
    condition     = can(regex("^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$", var.demo_chat_host))
    error_message = "demo_chat_host must be a lowercase host name."
  }
}

variable "demo_bot_host" {
  description = "The draft tab's host name. One level below the zone, so Cloudflare's free certificate covers it."
  type        = string
  default     = "inbox-core-bot.vnlabs.dev"

  validation {
    condition     = can(regex("^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$", var.demo_bot_host))
    error_message = "demo_bot_host must be a lowercase host name."
  }
}

variable "demo_models" {
  description = "The model routes behind the assistant, first route first, comma separated: gemini (Gemini Flash-Lite straight from Google, with GEMINI_API_KEY), openrouter (through OpenRouter, with OPENROUTER_API_KEY) or stand-in (no key, not a model). Each next route takes over when the one before fails. Only the first value of the models parameter: Terraform writes it once and never again, and the instance reads the parameter at every deploy, so change the routes or their order in Parameter Store, never here (docs/aws.md)."
  type        = string
  default     = "gemini,openrouter"

  validation {
    condition = (can(regex("^(stand-in|gemini|openrouter)(,(stand-in|gemini|openrouter))*$", var.demo_models))
    && length(distinct(split(",", var.demo_models))) == length(split(",", var.demo_models)))
    error_message = "demo_models must name stand-in, gemini or openrouter, each at most once, comma separated with no spaces, such as gemini,openrouter."
  }
}

variable "models_parameter" {
  description = "The parameter under parameter_prefix that holds the model routes in order (DEMO_MODELS). Terraform creates it from demo_models and then leaves its value to you."
  type        = string
  default     = "models"

  validation {
    condition     = can(regex("^[A-Za-z0-9_.-]+$", var.models_parameter))
    error_message = "models_parameter must be a plain parameter name."
  }
}

variable "demo_daily_budget_usd" {
  description = "The most the gateway may spend on the model in a day, in US dollars."
  type        = string
  default     = "1.00"

  validation {
    condition     = can(regex("^[0-9]+(\\.[0-9]{1,2})?$", var.demo_daily_budget_usd))
    error_message = "demo_daily_budget_usd must be a number such as 1.00."
  }
}

variable "demo_admin_email" {
  description = "The Chatwoot dashboard sign-in. Chatwoot sends it no mail; any address you recognise works."
  type        = string
  default     = "owner@quillmoor.example"

  validation {
    condition     = can(regex("^[^@\\s'\"]+@[^@\\s'\"]+$", var.demo_admin_email))
    error_message = "demo_admin_email must be an email address."
  }
}

variable "demo_extra_settings" {
  description = "Further bundle settings from deploy/demo/.env.example (rate limits, reset period, DEMO_MODE, DEMO_MODE_CHANNELS and DEMO_MODE_INBOXES for the first boot), as NAME = value, plus INSTAGRAM_CONFIGURATION_ID (digits only) for Instagram through Meta's Unified Login (docs/instagram.md). Never secrets. DEMO_LITELLM_UI may be off or private (the LiteLLM dashboard on the instance's loopback only, for Session Manager port forwarding: docs/aws.md), never on. Read at first boot only: later, change the mode, for every channel or one channel or inbox, with inbox-core-deploy set-mode on the host (docs/aws.md)."
  type        = map(string)
  default     = {}

  validation {
    condition = alltrue([for k, v in var.demo_extra_settings :
      k == "INSTAGRAM_CONFIGURATION_ID" ? can(regex("^[0-9]+$", v)) : (can(regex("^DEMO_[A-Z0-9_]+$", k)) && can(regex("^[A-Za-z0-9._:/@,=-]*$", v)) && !contains(["DEMO_TUNNEL_TOKEN", "DEMO_ALERT_URL", "DEMO_ENV_FILE", "DEMO_CLIENT_DIR", "DEMO_KNOWLEDGE", "DEMO_MODEL", "DEMO_MODELS"], k))
    ])
    error_message = "demo_extra_settings keys must be DEMO_* names, or INSTAGRAM_CONFIGURATION_ID with a digits-only value (not the secrets DEMO_TUNNEL_TOKEN and DEMO_ALERT_URL, which come from Parameter Store, nor DEMO_CLIENT_DIR or DEMO_KNOWLEDGE: name a client with demo_client, nor DEMO_MODEL or DEMO_MODELS: the models parameter holds the routes) and values plain words (letters, digits and . _ : / @ , = -)."
  }

  # demo.sh refuses on behind the tunnel as well; this stops it before an
  # instance is replaced with a settings file that cannot start.
  validation {
    condition     = contains(["off", "private"], lookup(var.demo_extra_settings, "DEMO_LITELLM_UI", "off"))
    error_message = "demo_extra_settings may set DEMO_LITELLM_UI only to off or private: on serves the LiteLLM dashboard through the proxy, for a local demo only (docs/demo.md); private keeps it on the instance's loopback, reached through Session Manager port forwarding (docs/aws.md)."
  }
}

# --- secrets: names only; the values never pass through Terraform ------------

variable "parameter_prefix" {
  description = "Parameter Store path under which the secrets live."
  type        = string
  default     = "/inbox-core/demo"

  validation {
    condition     = can(regex("^(/[A-Za-z0-9_.-]+)+$", var.parameter_prefix))
    error_message = "parameter_prefix must look like /inbox-core/demo."
  }
}

variable "secret_parameters" {
  description = "The bundle's secrets that every deploy needs: environment variable name => parameter name under parameter_prefix. Create each one as a SecureString yourself (docs/aws.md), except DEMO_TUNNEL_TOKEN with manage_cloudflare, which Terraform writes. The model keys are optional_secret_parameters, so a route without its key is skipped rather than stopping the deploy."
  type        = map(string)
  default = {
    DEMO_TUNNEL_TOKEN = "cloudflare-tunnel-token"
  }

  validation {
    condition = alltrue([for k, v in var.secret_parameters :
      can(regex("^[A-Z_][A-Z0-9_]*$", k)) && can(regex("^[A-Za-z0-9_.-]+$", v))
    ])
    error_message = "secret_parameters keys must be variable names and values plain parameter names."
  }

  validation {
    condition     = contains(keys(var.secret_parameters), "DEMO_TUNNEL_TOKEN")
    error_message = "secret_parameters must include DEMO_TUNNEL_TOKEN: the instance is reachable only through the tunnel."
  }

  validation {
    condition     = !contains(keys(var.secret_parameters), "DEMO_MODELS")
    error_message = "secret_parameters must not name DEMO_MODELS: the instance reads it from models_parameter."
  }
}

variable "optional_secret_parameters" {
  description = "Secrets the bundle uses only when they exist, named as in secret_parameters. A parameter that is missing, empty or still REPLACE_ME is skipped, so a deploy never waits for one; create it whenever you like and it is read at the next deploy (or sudo inbox-core-deploy reload-models, for a model key). GEMINI_API_KEY and OPENROUTER_API_KEY are the model routes' keys: a route whose key is missing is skipped with a warning, and the deploy fails only when no route in the models parameter has its key. DEMO_ALERT_URL is the Discord webhook URL that alerts go to (docs/aws.md). DEMO_SENTRY_DSN is the Sentry project address bug reports go to (docs/aws.md, Error tracking); without it the service sends none. GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET are the Google sign-in client Chatwoot's Gmail inbox uses (docs/chatwoot.md). DEMO_SMTP_PASSWORD is the Resend API key Chatwoot sends its password resets, invitations and notifications with; without it Chatwoot sends no email (docs/demo.md)."
  type        = map(string)
  default = {
    DEMO_ALERT_URL             = "alert-url"
    DEMO_SENTRY_DSN            = "sentry-dsn"
    DEMO_SMTP_PASSWORD         = "resend-api-key"
    GEMINI_API_KEY             = "gemini-api-key"
    GOOGLE_OAUTH_CLIENT_ID     = "google-oauth-client-id"
    GOOGLE_OAUTH_CLIENT_SECRET = "google-oauth-client-secret"
    OPENROUTER_API_KEY         = "openrouter-api-key"
  }

  validation {
    condition = alltrue([for k, v in var.optional_secret_parameters :
      can(regex("^[A-Z_][A-Z0-9_]*$", k)) && can(regex("^[A-Za-z0-9_.-]+$", v))
    ])
    error_message = "optional_secret_parameters keys must be variable names and values plain parameter names."
  }

  validation {
    condition     = !contains(keys(var.optional_secret_parameters), "DEMO_MODELS")
    error_message = "optional_secret_parameters must not name DEMO_MODELS: the instance reads it from models_parameter."
  }
}

# --- cost guard ---------------------------------------------------------------

variable "budget_limit_usd" {
  description = "Monthly AWS budget in US dollars. Mail goes out at 80% and 100% of actual spend and at 100% forecast."
  type        = number
  # The demo costs about 37.50 USD a month in ap-southeast-2 (docs/aws.md), so
  # 40 would mail the 80% alert every month.
  default = 50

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

# --- backups (docs/aws.md#backups) ---------------------------------------------

variable "backup_retention_days" {
  description = "Days a backup is kept before it expires. With backup_noncurrent_days, the longest a conversation deleted from the demo stays in a backup."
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

variable "backups_from_first_boot" {
  description = "Set up the scheduled backups in the user data, so a new instance backs up from its first boot. Changing it replaces the instance, so a running instance is set up in place instead (the backup_setup output); turn this on together with the next replacement. The initial_tag must have deploy/gitops/enable-backups.sh."
  type        = bool
  default     = false
}

# --- optional: the tunnel and DNS records through Cloudflare's API -------------

variable "manage_cloudflare" {
  description = "Create the tunnel, its public hostnames and the DNS records with the Cloudflare provider, and write the tunnel's token to Parameter Store. Needs cloudflare_account_id, cloudflare_zone_id and the CLOUDFLARE_API_TOKEN environment variable. The documented path (docs/aws.md); when false, make the tunnel in the dashboard."
  type        = bool
  default     = false
}

variable "cloudflare_account_id" {
  description = "Cloudflare account ID (manage_cloudflare only)."
  type        = string
  default     = ""
}

variable "cloudflare_zone_id" {
  description = "Zone ID of the domain the host names are in (manage_cloudflare only)."
  type        = string
  default     = ""
}

variable "cloudflare_api_token" {
  description = "Cloudflare API token (manage_cloudflare only). Leave it unset and export CLOUDFLARE_API_TOKEN at apply time instead, so the token is never in terraform.tfvars or a repository."
  type        = string
  default     = null
  sensitive   = true
}
