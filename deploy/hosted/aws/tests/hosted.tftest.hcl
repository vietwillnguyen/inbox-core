# The multi-client host's important properties, checked with mock providers: no
# AWS or Cloudflare account, no credentials, nothing created.
#   cd deploy/hosted/aws && terraform init -backend=false && terraform test

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_ec2_instance_type_offerings" {
    defaults = { locations = ["ap-southeast-2c", "ap-southeast-2a", "ap-southeast-2b"] }
  }
  mock_data "aws_ssm_parameter" {
    defaults = { insecure_value = "ami-0123456789abcdef0", value = "ami-0123456789abcdef0" }
  }
}

mock_provider "cloudflare" {
  mock_data "cloudflare_zero_trust_tunnel_cloudflared_token" {
    defaults = { token = "mock-tunnel-token" }
  }
  mock_resource "cloudflare_zero_trust_tunnel_cloudflared" {
    defaults = { id = "00000000-0000-4000-8000-000000000000" }
  }
}

variables {
  budget_email          = "alerts@example.com"
  client_repository     = "git@example.com:example-org/inbox-core-clients.git"
  chat_host             = "chat.example.com"
  client_domain         = "clients.example.com"
  cloudflare_account_id = "0123456789abcdef0123456789abcdef"
  cloudflare_zone_id    = "0123456789abcdef0123456789abcdef"
}

run "defaults" {
  command = apply

  # --- nothing reaches in -------------------------------------------------------
  assert {
    condition     = length(aws_security_group.instance.ingress) == 0
    error_message = "the instance's security group has no inbound rule"
  }
  assert {
    condition     = length(aws_default_security_group.host.ingress) == 0 && length(aws_default_security_group.host.egress) == 0
    error_message = "the VPC's default security group allows nothing"
  }
  assert {
    condition     = contains([for rule in aws_security_group.instance.egress : rule.from_port if rule.protocol == "tcp"], 22)
    error_message = "the client repository is read over SSH, so outbound port 22 is open"
  }
  assert {
    condition     = aws_instance.host.metadata_options[0].http_tokens == "required"
    error_message = "IMDSv2 is required"
  }

  # --- the user data names only where to read settings ----------------------------
  assert {
    condition = alltrue([
      strcontains(aws_instance.host.user_data, "--region\n    - \"ap-southeast-2\""),
      strcontains(aws_instance.host.user_data, "--prefix\n    - \"/inbox-core/hosted\""),
      strcontains(aws_instance.host.user_data, "--tag-pattern\n    - \"hosted-v*\""),
      strcontains(aws_instance.host.user_data, "--client-repository\n    - \"git@example.com:example-org/inbox-core-clients.git\""),
      strcontains(aws_instance.host.user_data, "--client-key-parameter\n    - \"/inbox-core/hosted/client-repo-deploy-key\""),
    ])
    error_message = "the user data names the region, the parameter prefix, the tag pattern, the client repository and its deploy key's parameter"
  }
  assert {
    condition     = !strcontains(aws_instance.host.user_data, "example.com\"\n    - --interval") && !strcontains(aws_instance.host.user_data, "clients.example.com") && !strcontains(aws_instance.host.user_data, "chat.example.com")
    error_message = "no host name of the stack is in the user data"
  }
  assert {
    condition     = !strcontains(aws_instance.host.user_data, "mock-tunnel-token") && !strcontains(aws_instance.host.user_data, "INBOX_CORE_MODEL_API_KEY")
    error_message = "no secret is in the user data"
  }

  # --- the role reads the prefix and nothing else ------------------------------------
  assert {
    condition = alltrue([
      contains(jsondecode(aws_iam_role_policy.read_parameters.policy).Statement[0].Resource, "arn:aws:ssm:ap-southeast-2:123456789012:parameter/inbox-core/hosted/*"),
      jsondecode(aws_iam_role_policy.read_parameters.policy).Statement[0].Effect == "Allow",
      !contains(jsondecode(aws_iam_role_policy.read_parameters.policy).Statement[0].Resource, "*"),
    ])
    error_message = "the role may read parameters under /inbox-core/hosted/* in the project's region, and no wider"
  }
  assert {
    condition = alltrue([
      jsondecode(aws_iam_role_policy.read_parameters.policy).Statement[1].Effect == "Deny",
      jsondecode(aws_iam_role_policy.read_parameters.policy).Statement[1].NotResource == jsondecode(aws_iam_role_policy.read_parameters.policy).Statement[0].Resource,
    ])
    error_message = "every other parameter is denied, whatever the managed policy allows"
  }

  # --- one wildcard record and tunnel rule, no record per client ----------------------
  assert {
    condition     = cloudflare_dns_record.clients.name == "*.clients.example.com" && cloudflare_dns_record.clients.proxied
    error_message = "one proxied wildcard record covers every client's tab"
  }
  assert {
    condition     = cloudflare_dns_record.chat.name == "chat.example.com"
    error_message = "the chat host has its own record"
  }
  assert {
    condition     = jsonencode([for rule in cloudflare_zero_trust_tunnel_cloudflared_config.host.config.ingress : try(rule.hostname, null)]) == jsonencode(["chat.example.com", "*.clients.example.com", null])
    error_message = "the tunnel serves the chat host and the wildcard, and answers anything else 404"
  }
  assert {
    condition     = alltrue([for rule in cloudflare_zero_trust_tunnel_cloudflared_config.host.config.ingress : try(rule.service == "http://proxy:80" || rule.service == "http_status:404", false)])
    error_message = "every public host name goes to the stack's proxy"
  }

  # --- no resource per client ---------------------------------------------------------
  assert {
    condition     = jsonencode(sort(keys(aws_ssm_parameter.host_settings))) == jsonencode(["BACKUP_BUCKET", "CHAT_HOST", "DOMAIN"])
    error_message = "the only parameters Terraform writes (besides the tunnel's token) are the two host names and the backup bucket, whatever the number of clients"
  }
  assert {
    condition     = length(aws_ssm_parameter.alert_url) == 0 && output.alert_url_parameter == null
    error_message = "no alert webhook is written until alert_url_version asks for it"
  }
  assert {
    condition     = aws_ssm_parameter.host_settings["DOMAIN"].name == "/inbox-core/hosted/host/DOMAIN" && aws_ssm_parameter.host_settings["DOMAIN"].value == "clients.example.com"
    error_message = "the client domain is a host setting the agent reads"
  }
  assert {
    condition     = aws_ssm_parameter.tunnel_token.name == "/inbox-core/hosted/installation/TUNNEL_TOKEN"
    error_message = "the tunnel's token is an installation parameter, which the agent hands to the tunnel"
  }

  # --- the backup bucket, private -------------------------------------------------------
  assert {
    condition     = aws_s3_bucket_public_access_block.backups.block_public_acls && aws_s3_bucket_public_access_block.backups.restrict_public_buckets
    error_message = "the backup bucket blocks every kind of public access"
  }
  assert {
    condition     = !contains(flatten([for statement in jsondecode(aws_iam_role_policy.backups.policy).Statement : statement.Action]), "s3:DeleteObject")
    error_message = "the instance role cannot delete a backup"
  }
  assert {
    condition     = alltrue([for statement in jsondecode(aws_iam_role_policy.backups.policy).Statement : !contains(["*", "s3:*"], try(statement.Action, "")) && !contains(try(tolist(statement.Action), []), "s3:*")])
    error_message = "the instance role names the s3 actions it has: no wildcard that would include a delete"
  }
  assert {
    condition     = alltrue([for resource in flatten([for statement in jsondecode(aws_iam_role_policy.backups.policy).Statement : statement.Resource]) : startswith(resource, aws_s3_bucket.backups.arn)])
    error_message = "the instance role reaches the backup bucket and no other"
  }
  assert {
    condition     = one(aws_s3_bucket_server_side_encryption_configuration.backups.rule).apply_server_side_encryption_by_default[0].sse_algorithm == "AES256"
    error_message = "every backup is encrypted with SSE-S3"
  }
  assert {
    condition     = jsondecode(aws_s3_bucket_policy.backups.policy).Statement[0].Effect == "Deny" && jsondecode(aws_s3_bucket_policy.backups.policy).Statement[0].Condition.Bool["aws:SecureTransport"] == "false"
    error_message = "the bucket refuses requests that are not over TLS"
  }
  assert {
    condition     = [for rule in aws_s3_bucket_lifecycle_configuration.backups.rule : rule.expiration[0].days if rule.id == "expire-backups"][0] == 30
    error_message = "backups expire after 30 days by default; the lifecycle rule is the only thing that deletes them"
  }
  assert {
    condition     = local.backup_prefix == "hosted" && var.region == "ap-southeast-2"
    error_message = "backups live under hosted/ in the project's one Region"
  }
  assert {
    condition     = strcontains(aws_ssm_parameter.host_settings["BACKUP_BUCKET"].value, "backups")
    error_message = "the agent reads the backup bucket's name from a host setting"
  }
}

# The point of the whole module: what a person does to add a client changes
# nothing here. Settings, a second plan with more host settings and a different
# budget leave the rendered user data, and so the instance, as it was.
run "adding_settings_leaves_the_user_data" {
  command = apply

  variables {
    budget_limit_usd = 200
    host_settings = {
      SUPER_ADMIN_EMAIL = "owner@example.com"
      PRODUCT_NAME      = "Example Inbox"
      LIST_BRANCH       = "main"
    }
  }

  assert {
    condition     = output.user_data_sha256 == run.defaults.user_data_sha256
    error_message = "host settings and budget are not in the user data: the instance is not replaced"
  }
  assert {
    condition     = length(aws_ssm_parameter.host_settings) == 6
    error_message = "each host setting is one parameter, not one per client"
  }
}

# Where to read settings is what the user data does name: moving it is a
# deliberate replacement.
run "moving_where_settings_are_read_changes_it" {
  command = apply

  variables {
    parameter_prefix = "/inbox-core/other"
  }

  assert {
    condition     = output.user_data_sha256 != run.defaults.user_data_sha256
    error_message = "a different parameter prefix is a different place to read settings"
  }
  assert {
    condition     = contains(jsondecode(aws_iam_role_policy.read_parameters.policy).Statement[0].Resource, "arn:aws:ssm:ap-southeast-2:123456789012:parameter/inbox-core/other/*")
    error_message = "the role follows the prefix"
  }
}

# --- refused inputs ---------------------------------------------------------------

run "the_alert_webhook_is_a_secret_written_by_code" {
  command = apply

  variables {
    alert_url         = "https://discord.com/api/webhooks/42/hook-token"
    alert_url_version = 1
  }

  assert {
    condition     = aws_ssm_parameter.alert_url[0].name == "/inbox-core/hosted/host/ALERT_URL" && aws_ssm_parameter.alert_url[0].type == "SecureString"
    error_message = "VN Labs' webhook is the encrypted parameter the agent reads as the host setting ALERT_URL"
  }
  assert {
    condition     = aws_ssm_parameter.alert_url[0].value_wo_version == 1 && !contains(keys(aws_ssm_parameter.host_settings), "ALERT_URL")
    error_message = "the webhook is a write-only value, never one of the plain host settings"
  }
  assert {
    condition     = aws_ssm_parameter.alert_url[0].overwrite == true
    error_message = "a parameter made by hand is taken over by the apply, not by an import that would store its value in the state"
  }
  assert {
    condition     = output.user_data_sha256 == run.defaults.user_data_sha256
    error_message = "writing the webhook does not change the user data, so the instance is not replaced"
  }
}

run "a_later_apply_needs_no_webhook" {
  command = plan

  variables {
    alert_url_version = 1
  }

  assert {
    condition     = length(aws_ssm_parameter.alert_url) == 1
    error_message = "an apply without the webhook keeps the parameter"
  }
}

run "an_alert_webhook_that_is_not_discords_is_refused" {
  command = plan

  variables {
    alert_url         = "https://hooks.example.com/services/42"
    alert_url_version = 1
  }

  expect_failures = [var.alert_url]
}

run "only_the_project_region" {
  command = plan

  variables {
    region = "us-east-1"
  }

  expect_failures = [var.region]
}

run "a_client_host_setting_cannot_replace_the_names_the_stack_needs" {
  command = plan

  variables {
    host_settings = { CHAT_HOST = "evil.example.com" }
  }

  expect_failures = [var.host_settings]
}

run "a_prefix_with_a_trailing_slash_is_refused" {
  command = plan

  variables {
    parameter_prefix = "/inbox-core/hosted/"
  }

  expect_failures = [var.parameter_prefix]
}
