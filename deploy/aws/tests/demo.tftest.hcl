# The demo's important properties, checked with mock providers: no AWS or
# Cloudflare account, no credentials, nothing created.
#   cd deploy/aws && terraform init -backend=false && terraform test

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
  initial_tag  = "demo-v0.1.0"
  budget_email = "alerts@example.com"
}

run "defaults" {
  command = apply

  # --- nothing reaches in -----------------------------------------------------
  assert {
    condition     = length(aws_security_group.instance.ingress) == 0
    error_message = "the instance's security group has no inbound rule"
  }
  assert {
    condition     = length(aws_default_security_group.demo.ingress) == 0 && length(aws_default_security_group.demo.egress) == 0
    error_message = "the VPC's default security group allows nothing"
  }
  assert {
    condition     = jsonencode(sort([for rule in aws_security_group.instance.egress : "${rule.protocol}/${rule.from_port}-${rule.to_port}"])) == jsonencode(["tcp/443-443", "tcp/587-587", "tcp/7844-7844", "tcp/80-80", "tcp/993-993", "udp/7844-7844"])
    error_message = "outbound is limited to HTTP, HTTPS, the tunnel's port and the email inbox's IMAP and mail submission"
  }
  assert {
    condition     = !aws_subnet.demo.map_public_ip_on_launch
    error_message = "the subnet does not hand out public addresses to whatever is launched in it"
  }

  # --- the instance -------------------------------------------------------------
  assert {
    condition     = aws_instance.demo.metadata_options[0].http_tokens == "required"
    error_message = "IMDSv2 is required"
  }
  assert {
    condition     = aws_instance.demo.metadata_options[0].http_put_response_hop_limit == 1
    error_message = "containers cannot reach the instance metadata service"
  }
  assert {
    condition     = aws_instance.demo.root_block_device[0].encrypted && aws_instance.demo.root_block_device[0].volume_type == "gp3" && aws_instance.demo.root_block_device[0].volume_size == 30
    error_message = "the root volume is an encrypted 30 GB gp3 volume"
  }
  assert {
    condition     = aws_instance.demo.instance_type == "t4g.medium" && aws_instance.demo.ami == "ami-0123456789abcdef0"
    error_message = "a t4g.medium from the looked-up image by default"
  }
  assert {
    condition     = aws_instance.demo.credit_specification[0].cpu_credits == "standard"
    error_message = "CPU credits are standard by default: throttled, never billed extra"
  }
  assert {
    condition     = data.aws_ssm_parameter.ami.name == "/aws/service/canonical/ubuntu/server/24.04/stable/current/arm64/hvm/ebs-gp3/ami-id"
    error_message = "the image is Canonical's Ubuntu 24.04 for arm64"
  }
  assert {
    condition     = aws_subnet.demo.availability_zone == "ap-southeast-2a"
    error_message = "the first zone (in name order) that offers the instance type"
  }

  # --- the role reads the named parameters and nothing else --------------------
  assert {
    condition     = aws_iam_role_policy_attachment.ssm_core.policy_arn == "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
    error_message = "Session Manager through the managed-instance policy"
  }
  assert {
    condition = jsondecode(aws_iam_role_policy.read_secrets.policy).Statement[0] == {
      Sid    = "ReadTheDemoSecrets"
      Effect = "Allow"
      Action = ["ssm:GetParameter", "ssm:GetParameters"]
      Resource = [
        "arn:aws:ssm:ap-southeast-2:123456789012:parameter/inbox-core/demo/alert-url",
        "arn:aws:ssm:ap-southeast-2:123456789012:parameter/inbox-core/demo/cloudflare-tunnel-token",
        "arn:aws:ssm:ap-southeast-2:123456789012:parameter/inbox-core/demo/gemini-api-key",
        "arn:aws:ssm:ap-southeast-2:123456789012:parameter/inbox-core/demo/google-oauth-client-id",
        "arn:aws:ssm:ap-southeast-2:123456789012:parameter/inbox-core/demo/google-oauth-client-secret",
        "arn:aws:ssm:ap-southeast-2:123456789012:parameter/inbox-core/demo/models",
        "arn:aws:ssm:ap-southeast-2:123456789012:parameter/inbox-core/demo/openrouter-api-key",
        "arn:aws:ssm:ap-southeast-2:123456789012:parameter/inbox-core/demo/resend-api-key",
        "arn:aws:ssm:ap-southeast-2:123456789012:parameter/inbox-core/demo/sentry-dsn",
      ]
    }
    error_message = "the role may read exactly the tunnel token, the models parameter, both model keys, the optional alert URL, the optional Sentry address, the optional Google client and the optional Resend key"
  }
  assert {
    condition = (
      jsondecode(aws_iam_role_policy.read_secrets.policy).Statement[1].Effect == "Deny" &&
      jsondecode(aws_iam_role_policy.read_secrets.policy).Statement[1].NotResource == jsondecode(aws_iam_role_policy.read_secrets.policy).Statement[0].Resource &&
      contains(jsondecode(aws_iam_role_policy.read_secrets.policy).Statement[1].Action, "ssm:GetParametersByPath")
    )
    error_message = "every other parameter is denied, overriding the managed policy's ssm:GetParameter on *"
  }
  assert {
    condition     = !strcontains(aws_iam_role_policy.read_secrets.policy, "*")
    error_message = "no wildcard in the secrets policy"
  }
  assert {
    condition = jsondecode(aws_iam_role_policy.write_model_settings.policy).Statement == [
      {
        Sid    = "WriteTheRoutesAndTheTwoModelKeys"
        Effect = "Allow"
        Action = ["ssm:PutParameter"]
        Resource = [
          "arn:aws:ssm:ap-southeast-2:123456789012:parameter/inbox-core/demo/gemini-api-key",
          "arn:aws:ssm:ap-southeast-2:123456789012:parameter/inbox-core/demo/models",
          "arn:aws:ssm:ap-southeast-2:123456789012:parameter/inbox-core/demo/openrouter-api-key",
        ]
      },
    ]
    error_message = "the role may write the route order and the two model keys, and no other parameter"
  }
  assert {
    condition = alltrue([
      for arn in jsondecode(aws_iam_role_policy.write_model_settings.policy).Statement[0].Resource :
      contains(jsondecode(aws_iam_role_policy.read_secrets.policy).Statement[0].Resource, arn)
    ])
    error_message = "every parameter the role may write it may also read, so the explicit deny on other parameters does not block the broker"
  }

  # --- the user data carries no secret ------------------------------------------
  assert {
    condition     = startswith(aws_instance.demo.user_data, "#cloud-config\n")
    error_message = "the user data is cloud-config"
  }
  assert {
    condition     = can(yamldecode(aws_instance.demo.user_data))
    error_message = "the user data is valid YAML"
  }
  assert {
    condition = alltrue([for needle in [
      "DEMO_DOMAIN=inbox-core.vnlabs.dev", "DEMO_CHAT_HOST=inbox-core-chat.vnlabs.dev", "DEMO_TUNNEL=on", "refs/tags/demo-v0.1.0",
      "DEMO_MODELS=/inbox-core/demo/models", "AWS_REGION=ap-southeast-2", "--secrets-command",
    ] : strcontains(aws_instance.demo.user_data, needle)])
    error_message = "the user data pins the initial tag, writes the settings and names the parameters"
  }
  assert {
    condition     = !can(regex("(?m)^\\s*(OPENROUTER_API_KEY|GEMINI_API_KEY|DEMO_TUNNEL_TOKEN)=[^/]", aws_instance.demo.user_data))
    error_message = "the user data never holds a secret's value, only parameter names"
  }
  assert {
    condition     = length(yamldecode(aws_instance.demo.user_data).write_files) == 3
    error_message = "the settings, the parameter names and the secrets step are written"
  }
  assert {
    condition     = !strcontains(aws_instance.demo.user_data, "--client-")
    error_message = "without demo_client the host runs the bundled shop"
  }
  assert {
    condition     = strcontains(aws_instance.demo.user_data, "OPTIONAL_PARAMETERS=\"DEMO_ALERT_URL=/inbox-core/demo/alert-url DEMO_SENTRY_DSN=/inbox-core/demo/sentry-dsn DEMO_SMTP_PASSWORD=/inbox-core/demo/resend-api-key GEMINI_API_KEY=/inbox-core/demo/gemini-api-key GOOGLE_OAUTH_CLIENT_ID=/inbox-core/demo/google-oauth-client-id GOOGLE_OAUTH_CLIENT_SECRET=/inbox-core/demo/google-oauth-client-secret OPENROUTER_API_KEY=/inbox-core/demo/openrouter-api-key\"")
    error_message = "the alert webhook, both model keys, the Google client and the Resend key are read when their parameters exist, and skipped when not"
  }
  assert {
    condition = output.optional_parameters == {
      DEMO_ALERT_URL             = "/inbox-core/demo/alert-url"
      DEMO_SENTRY_DSN            = "/inbox-core/demo/sentry-dsn"
      DEMO_SMTP_PASSWORD         = "/inbox-core/demo/resend-api-key"
      GEMINI_API_KEY             = "/inbox-core/demo/gemini-api-key"
      GOOGLE_OAUTH_CLIENT_ID     = "/inbox-core/demo/google-oauth-client-id"
      GOOGLE_OAUTH_CLIENT_SECRET = "/inbox-core/demo/google-oauth-client-secret"
      OPENROUTER_API_KEY         = "/inbox-core/demo/openrouter-api-key"
    }
    error_message = "the optional parameters are an output, apart from the ones to create"
  }

  # --- the model routes: a parameter, never the user data ----------------------
  assert {
    condition     = !can(regex("(?m)^\\s*DEMO_MODELS?=[a-z]", aws_instance.demo.user_data)) && !strcontains(aws_instance.demo.user_data, "gemini,openrouter")
    error_message = "the model routes are not in the user data, so changing them never replaces the instance"
  }
  assert {
    condition     = aws_ssm_parameter.models.name == "/inbox-core/demo/models" && aws_ssm_parameter.models.type == "String" && nonsensitive(aws_ssm_parameter.models.value) == "gemini,openrouter"
    error_message = "Terraform writes the first value of the models parameter: Gemini direct first, OpenRouter after it"
  }
  assert {
    condition     = output.models_parameter == "/inbox-core/demo/models"
    error_message = "the models parameter is an output"
  }

  # --- the cost guard ------------------------------------------------------------
  assert {
    condition     = aws_budgets_budget.monthly.limit_amount == "50.00" && aws_budgets_budget.monthly.time_unit == "MONTHLY" && aws_budgets_budget.monthly.limit_unit == "USD"
    error_message = "a 50 USD monthly budget"
  }
  assert {
    condition     = length(aws_budgets_budget.monthly.notification) == 3 && alltrue([for n in aws_budgets_budget.monthly.notification : n.subscriber_email_addresses == toset(["alerts@example.com"])])
    error_message = "three alerts, all to the configured address"
  }

  # --- the region -------------------------------------------------------------------
  assert {
    condition     = output.region == "ap-southeast-2"
    error_message = "everything regional is in ap-southeast-2 by default, the only region the account allows"
  }

  # --- what to open once it is up, and never a secret -------------------------
  assert {
    condition = (output.addresses.visitor_page == "https://inbox-core.vnlabs.dev"
      && output.addresses.owner_dashboard == "https://inbox-core-chat.vnlabs.dev"
      && output.addresses.draft_tab == "https://inbox-core-bot.vnlabs.dev/tab"
    && output.addresses.reports == "https://inbox-core-chat.vnlabs.dev/app/accounts/1/reports/overview")
    error_message = "the addresses name the three public host names"
  }
  assert {
    condition     = strcontains(output.addresses.dashboard_sign_in, "/opt/inbox-core/deploy/demo/.local/people.env")
    error_message = "the sign-in is named by where it is kept on the instance"
  }

  # --- Cloudflare is off unless asked for -----------------------------------------
  assert {
    condition     = length(cloudflare_zero_trust_tunnel_cloudflared.demo) == 0 && length(cloudflare_dns_record.demo) == 0 && length(aws_ssm_parameter.tunnel_token) == 0
    error_message = "nothing is created in Cloudflare, and no parameter value is written, by default"
  }
  assert {
    condition     = output.parameters_to_create == { DEMO_TUNNEL_TOKEN = "/inbox-core/demo/cloudflare-tunnel-token" }
    error_message = "without manage_cloudflare, the tunnel token is the one required secret created by hand"
  }
}

run "region_and_instance_type_are_variables" {
  command = plan

  variables {
    region              = "eu-west-1"
    instance_type       = "t3.medium"
    architecture        = "amd64"
    root_volume_size_gb = 40
    budget_limit_usd    = 25
    cpu_credits         = "unlimited"
  }

  assert {
    condition     = aws_instance.demo.credit_specification[0].cpu_credits == "unlimited"
    error_message = "the CPU credit mode follows the variable"
  }

  assert {
    condition     = aws_instance.demo.instance_type == "t3.medium" && aws_instance.demo.root_block_device[0].volume_size == 40
    error_message = "the instance type and volume size follow the variables"
  }
  assert {
    condition     = data.aws_ssm_parameter.ami.name == "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"
    error_message = "the image follows the architecture"
  }
  assert {
    condition     = output.region == "eu-west-1" && strcontains(aws_instance.demo.user_data, "AWS_REGION=eu-west-1")
    error_message = "the region follows the variable, on the host too"
  }
  assert {
    condition     = aws_budgets_budget.monthly.limit_amount == "25.00"
    error_message = "the budget follows the variable"
  }
}

run "cloudflare_managed" {
  command = apply

  variables {
    manage_cloudflare     = true
    cloudflare_account_id = "0123456789abcdef0123456789abcdef"
    cloudflare_zone_id    = "fedcba9876543210fedcba9876543210"
  }

  assert {
    condition     = length(cloudflare_dns_record.demo) == 3 && alltrue([for r in cloudflare_dns_record.demo : r.proxied && r.type == "CNAME" && r.content == "00000000-0000-4000-8000-000000000000.cfargotunnel.com"])
    error_message = "three proxied records point at the tunnel"
  }
  assert {
    condition = jsonencode([for rule in cloudflare_zero_trust_tunnel_cloudflared_config.demo[0].config.ingress : "${coalesce(rule.hostname, "*")}=${rule.service}"]) == jsonencode([
      "inbox-core.vnlabs.dev=http://proxy:80",
      "inbox-core-chat.vnlabs.dev=http://proxy:80",
      "inbox-core-bot.vnlabs.dev=http://proxy:80",
      "*=http_status:404",
    ])
    error_message = "every host goes to the proxy, everything else is 404"
  }
  assert {
    condition     = aws_ssm_parameter.tunnel_token[0].name == "/inbox-core/demo/cloudflare-tunnel-token" && aws_ssm_parameter.tunnel_token[0].type == "SecureString"
    error_message = "the tunnel's token goes to the parameter the instance reads"
  }
  assert {
    condition     = contains(jsondecode(aws_iam_role_policy.read_secrets.policy).Statement[0].Resource, "arn:aws:ssm:ap-southeast-2:123456789012:parameter${aws_ssm_parameter.tunnel_token[0].name}")
    error_message = "the instance role may read the parameter Terraform writes"
  }
  assert {
    condition     = strcontains(aws_instance.demo.user_data, "DEMO_TUNNEL_TOKEN=${aws_ssm_parameter.tunnel_token[0].name}")
    error_message = "the instance fetches the token from the parameter Terraform writes"
  }
  assert {
    condition     = output.parameters_to_create == {}
    error_message = "with manage_cloudflare, no required secret is left to create by hand (the model keys are optional)"
  }
  assert {
    condition     = output.tunnel_id == "00000000-0000-4000-8000-000000000000"
    error_message = "the tunnel's ID is an output"
  }
}

run "cloudflare_managed_follows_the_parameter_names" {
  command = apply

  variables {
    manage_cloudflare     = true
    cloudflare_account_id = "0123456789abcdef0123456789abcdef"
    cloudflare_zone_id    = "fedcba9876543210fedcba9876543210"
    parameter_prefix      = "/demo/sydney"
    secret_parameters = {
      GEMINI_API_KEY    = "gemini"
      DEMO_TUNNEL_TOKEN = "tunnel"
    }
    optional_secret_parameters = {}
  }

  assert {
    condition     = aws_ssm_parameter.tunnel_token[0].name == "/demo/sydney/tunnel"
    error_message = "Terraform writes the token under the configured prefix and name"
  }
  assert {
    condition = jsondecode(aws_iam_role_policy.read_secrets.policy).Statement[0].Resource == [
      "arn:aws:ssm:ap-southeast-2:123456789012:parameter/demo/sydney/gemini",
      "arn:aws:ssm:ap-southeast-2:123456789012:parameter/demo/sydney/models",
      "arn:aws:ssm:ap-southeast-2:123456789012:parameter/demo/sydney/tunnel",
    ]
    error_message = "the role reads exactly the renamed parameters, and no optional one when there is none"
  }
  assert {
    condition     = strcontains(aws_instance.demo.user_data, "OPTIONAL_PARAMETERS=\"\"")
    error_message = "no optional parameter is read when none is named"
  }
  assert {
    condition     = strcontains(aws_instance.demo.user_data, "DEMO_TUNNEL_TOKEN=/demo/sydney/tunnel") && strcontains(aws_instance.demo.user_data, "GEMINI_API_KEY=/demo/sydney/gemini")
    error_message = "the instance reads the renamed parameters"
  }
  assert {
    condition     = output.parameters_to_create == { GEMINI_API_KEY = "/demo/sydney/gemini" }
    error_message = "only the Gemini key is left to create by hand"
  }
}

run "cloudflare_managed_needs_ids" {
  command = plan

  variables {
    manage_cloudflare = true
  }

  expect_failures = [cloudflare_zero_trust_tunnel_cloudflared.demo]
}

run "conversations_can_be_kept" {
  command = plan

  variables {
    demo_extra_settings = { DEMO_RESET_DAYS = "off" }
  }

  assert {
    condition     = strcontains(aws_instance.demo.user_data, "DEMO_RESET_DAYS=off")
    error_message = "DEMO_RESET_DAYS=off reaches the bundle's settings"
  }
}

run "modes_by_channel_and_inbox_reach_the_settings" {
  command = plan

  variables {
    demo_extra_settings = { DEMO_MODE = "draft", DEMO_MODE_CHANNELS = "web_widget=auto,email=draft", DEMO_MODE_INBOXES = "12=off" }
  }

  assert {
    condition     = strcontains(aws_instance.demo.user_data, "DEMO_MODE_CHANNELS=web_widget=auto,email=draft")
    error_message = "the modes by channel reach the bundle's settings"
  }

  assert {
    condition     = strcontains(aws_instance.demo.user_data, "DEMO_MODE_INBOXES=12=off")
    error_message = "the modes by inbox reach the bundle's settings"
  }
}

run "a_value_that_could_run_in_the_shell_is_refused" {
  command = plan

  variables {
    demo_extra_settings = { DEMO_MODE_CHANNELS = "web_widget=auto;reboot" }
  }

  expect_failures = [var.demo_extra_settings]
}

run "instagram_configuration_id_reaches_the_settings" {
  command = plan

  variables {
    demo_extra_settings = { INSTAGRAM_CONFIGURATION_ID = "2538373903324580" }
  }

  assert {
    condition     = strcontains(aws_instance.demo.user_data, "INSTAGRAM_CONFIGURATION_ID=2538373903324580")
    error_message = "the Unified Login configuration ID reaches the bundle's settings"
  }
}

run "instagram_configuration_id_must_be_digits" {
  command = plan

  variables {
    demo_extra_settings = { INSTAGRAM_CONFIGURATION_ID = "abc-123" }
  }

  expect_failures = [var.demo_extra_settings]
}

run "the_litellm_dashboard_through_the_proxy_is_refused" {
  command = plan

  variables {
    demo_extra_settings = { DEMO_LITELLM_UI = "on" }
  }

  expect_failures = [var.demo_extra_settings]
}

run "the_litellm_dashboard_on_loopback_only_is_accepted" {
  command = plan

  variables {
    demo_extra_settings = { DEMO_LITELLM_UI = "private", DEMO_LITELLM_UI_PORT = "4000" }
  }

  assert {
    condition     = strcontains(aws_instance.demo.user_data, "DEMO_LITELLM_UI=private")
    error_message = "the private dashboard setting does not reach the host's settings"
  }
}

run "budget_email_is_checked" {
  command = plan

  variables {
    budget_email = "not-an-address"
  }

  expect_failures = [var.budget_email]
}

run "cpu_credits_is_checked" {
  command = plan

  variables {
    cpu_credits = "burst"
  }

  expect_failures = [var.cpu_credits]
}

run "the_tunnel_token_is_required" {
  command = plan

  variables {
    secret_parameters = { OPENROUTER_API_KEY = "openrouter-api-key" }
  }

  expect_failures = [var.secret_parameters]
}

run "the_model_routes_are_only_the_parameters_first_value" {
  command = plan

  # After the defaults run's apply wrote gemini,openrouter.
  variables {
    demo_models = "openrouter,gemini"
  }

  assert {
    condition     = nonsensitive(aws_ssm_parameter.models.value) == "gemini,openrouter"
    error_message = "a later demo_models never overwrites the parameter: its value is changed in Parameter Store"
  }
  assert {
    condition     = !strcontains(aws_instance.demo.user_data, "openrouter,gemini")
    error_message = "demo_models never reaches the user data"
  }
}

run "an_unknown_route_is_refused" {
  command = plan

  variables {
    demo_models = "gemini,gpt"
  }

  expect_failures = [var.demo_models]
}

run "a_route_named_twice_is_refused" {
  command = plan

  variables {
    demo_models = "gemini,gemini"
  }

  expect_failures = [var.demo_models]
}

run "the_model_routes_are_not_a_first_boot_setting" {
  command = plan

  variables {
    demo_extra_settings = { DEMO_MODEL = "gemini" }
  }

  expect_failures = [var.demo_extra_settings]
}

run "a_model_key_named_in_both_maps_is_required" {
  command = plan

  variables {
    secret_parameters = {
      OPENROUTER_API_KEY = "openrouter-api-key"
      DEMO_TUNNEL_TOKEN  = "cloudflare-tunnel-token"
    }
  }

  assert {
    condition     = strcontains(aws_instance.demo.user_data, "SECRET_PARAMETERS=\"DEMO_MODELS=/inbox-core/demo/models DEMO_TUNNEL_TOKEN=/inbox-core/demo/cloudflare-tunnel-token OPENROUTER_API_KEY=/inbox-core/demo/openrouter-api-key\"")
    error_message = "a key in secret_parameters is required, as an instance made before the keys were optional had it"
  }
  assert {
    condition     = strcontains(aws_instance.demo.user_data, "OPTIONAL_PARAMETERS=\"DEMO_ALERT_URL=/inbox-core/demo/alert-url DEMO_SENTRY_DSN=/inbox-core/demo/sentry-dsn DEMO_SMTP_PASSWORD=/inbox-core/demo/resend-api-key GEMINI_API_KEY=/inbox-core/demo/gemini-api-key GOOGLE_OAUTH_CLIENT_ID=/inbox-core/demo/google-oauth-client-id GOOGLE_OAUTH_CLIENT_SECRET=/inbox-core/demo/google-oauth-client-secret\"")
    error_message = "and it is not read a second time as an optional one"
  }
}

run "the_models_parameter_is_not_a_secret_name" {
  command = plan

  variables {
    secret_parameters = {
      DEMO_MODELS       = "models"
      DEMO_TUNNEL_TOKEN = "cloudflare-tunnel-token"
    }
  }

  expect_failures = [var.secret_parameters]
}

run "a_client_pinned_to_a_commit" {
  command = plan

  variables {
    demo_client = {
      repository = "https://github.com/vietwillnguyen/vietnam-hearts.git"
      commit     = "0123456789abcdef0123456789abcdef01234567"
      directory  = "inbox"
      knowledge  = "answers.md"
    }
  }

  assert {
    condition = jsonencode(slice(yamldecode(aws_instance.demo.user_data).runcmd[5], 15, 23)) == jsonencode([
      "--client-repository", "https://github.com/vietwillnguyen/vietnam-hearts.git",
      "--client-commit", "0123456789abcdef0123456789abcdef01234567",
      "--client-directory", "inbox",
      "--client-knowledge", "answers.md",
    ])
    error_message = "the host is told the client's repository, commit, directory and knowledge file"
  }
}

run "a_client_pinned_to_a_commit_follows_no_branch" {
  command = plan

  variables {
    demo_client = {
      repository = "https://example.com/client.git"
      commit     = "0123456789abcdef0123456789abcdef01234567"
      directory  = "inbox"
    }
  }

  assert {
    condition     = !strcontains(aws_instance.demo.user_data, "--client-branch")
    error_message = "without a branch the user data is the same as before branches existed, so no instance is replaced"
  }
}

run "a_client_that_follows_a_branch" {
  command = plan

  variables {
    demo_client = {
      repository = "https://github.com/vietwillnguyen/vietnam-hearts.git"
      commit     = "0123456789abcdef0123456789abcdef01234567"
      directory  = "inbox"
      knowledge  = "answers.md"
      branch     = "main"
    }
  }

  assert {
    condition = jsonencode(slice(yamldecode(aws_instance.demo.user_data).runcmd[5], 15, 25)) == jsonencode([
      "--client-repository", "https://github.com/vietwillnguyen/vietnam-hearts.git",
      "--client-commit", "0123456789abcdef0123456789abcdef01234567",
      "--client-directory", "inbox",
      "--client-knowledge", "answers.md",
      "--client-branch", "main",
    ])
    error_message = "the host is told the branch to follow after the commit it starts from"
  }
}

run "a_client_branch_is_a_plain_branch_name" {
  command = plan

  variables {
    demo_client = {
      repository = "https://example.com/client.git"
      commit     = "0123456789abcdef0123456789abcdef01234567"
      directory  = "inbox"
      branch     = "-main"
    }
  }

  expect_failures = [var.demo_client]
}

run "a_client_branch_has_no_dot_dot" {
  command = plan

  variables {
    demo_client = {
      repository = "https://example.com/client.git"
      commit     = "0123456789abcdef0123456789abcdef01234567"
      directory  = "inbox"
      branch     = "a..b"
    }
  }

  expect_failures = [var.demo_client]
}

run "a_client_knowledge_file_defaults_to_knowledge_md" {
  command = plan

  variables {
    demo_client = {
      repository = "https://example.com/client.git"
      commit     = "0123456789abcdef0123456789abcdef01234567"
      directory  = "clients/acme"
    }
  }

  assert {
    condition     = strcontains(aws_instance.demo.user_data, "- --client-knowledge\n    - \"knowledge.md\"\n")
    error_message = "the knowledge file is knowledge.md unless named"
  }
}

run "a_client_is_named_by_commit_not_branch" {
  command = plan

  variables {
    demo_client = {
      repository = "https://github.com/vietwillnguyen/vietnam-hearts.git"
      commit     = "main"
      directory  = "inbox"
    }
  }

  expect_failures = [var.demo_client]
}

run "a_client_is_fetched_over_https" {
  command = plan

  variables {
    demo_client = {
      repository = "git@github.com:vietwillnguyen/vietnam-hearts.git"
      commit     = "0123456789abcdef0123456789abcdef01234567"
      directory  = "inbox"
    }
  }

  expect_failures = [var.demo_client]
}

run "a_client_directory_stays_in_its_repository" {
  command = plan

  variables {
    demo_client = {
      repository = "https://github.com/vietwillnguyen/vietnam-hearts.git"
      commit     = "0123456789abcdef0123456789abcdef01234567"
      directory  = "inbox/../.."
    }
  }

  expect_failures = [var.demo_client]
}

run "a_client_knowledge_file_stays_in_its_directory" {
  command = plan

  variables {
    demo_client = {
      repository = "https://github.com/vietwillnguyen/vietnam-hearts.git"
      commit     = "0123456789abcdef0123456789abcdef01234567"
      directory  = "inbox"
      knowledge  = "../secrets.md"
    }
  }

  expect_failures = [var.demo_client]
}

run "a_client_is_not_named_through_extra_settings" {
  command = plan

  variables {
    demo_extra_settings = { DEMO_CLIENT_DIR = "/opt/client" }
  }

  expect_failures = [var.demo_extra_settings]
}

run "the_alert_webhook_is_not_written_into_the_user_data" {
  command = plan

  variables {
    demo_extra_settings = { DEMO_ALERT_URL = "https://discord.com/api/webhooks/1/token" }
  }

  expect_failures = [var.demo_extra_settings]
}

run "a_delivery_mode_is_a_first_boot_setting" {
  command = plan

  variables {
    demo_extra_settings = { DEMO_MODE = "draft" }
  }

  assert {
    condition     = strcontains(aws_instance.demo.user_data, "DEMO_MODE=draft")
    error_message = "DEMO_MODE is the first boot's mode; set-mode changes it later"
  }
}

run "a_parameter_both_required_and_optional_is_required" {
  command = plan

  variables {
    optional_secret_parameters = { DEMO_TUNNEL_TOKEN = "another-tunnel-token" }
  }

  assert {
    condition     = strcontains(aws_instance.demo.user_data, "OPTIONAL_PARAMETERS=\"\"") && strcontains(aws_instance.demo.user_data, "DEMO_TUNNEL_TOKEN=/inbox-core/demo/cloudflare-tunnel-token")
    error_message = "a variable secret_parameters requires is read as required, once"
  }
}

# --- backups (docs/aws.md#backups) ---------------------------------------------

run "backups" {
  command = apply

  assert {
    condition     = aws_s3_bucket.backups.bucket == "inbox-core-demo-backups-123456789012" && output.backup_bucket == aws_s3_bucket.backups.bucket
    error_message = "one backup bucket, named for the demo and the account"
  }
  assert {
    condition     = !aws_s3_bucket.backups.force_destroy
    error_message = "terraform destroy never deletes backups with the bucket"
  }
  assert {
    condition = (aws_s3_bucket_public_access_block.backups.block_public_acls && aws_s3_bucket_public_access_block.backups.block_public_policy
    && aws_s3_bucket_public_access_block.backups.ignore_public_acls && aws_s3_bucket_public_access_block.backups.restrict_public_buckets)
    error_message = "every kind of public access to the backups is blocked"
  }
  assert {
    condition     = one(aws_s3_bucket_ownership_controls.backups.rule).object_ownership == "BucketOwnerEnforced"
    error_message = "no object ACLs: the bucket's policy alone decides who reads a backup"
  }
  assert {
    condition     = one(one(aws_s3_bucket_server_side_encryption_configuration.backups.rule).apply_server_side_encryption_by_default).sse_algorithm == "AES256"
    error_message = "every backup is encrypted at rest"
  }
  assert {
    condition     = one(aws_s3_bucket_versioning.backups.versioning_configuration).status == "Enabled"
    error_message = "a backup the instance writes again keeps its earlier version"
  }
  assert {
    condition = jsondecode(aws_s3_bucket_policy.backups.policy).Statement[0] == {
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.backups.arn, "${aws_s3_bucket.backups.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }
    error_message = "the bucket refuses plain HTTP"
  }

  # --- they expire, and nothing else deletes them ----------------------------------
  assert {
    condition = (
      aws_s3_bucket_lifecycle_configuration.backups.rule[0].expiration[0].days == 30 &&
      aws_s3_bucket_lifecycle_configuration.backups.rule[0].noncurrent_version_expiration[0].noncurrent_days == 7 &&
      aws_s3_bucket_lifecycle_configuration.backups.rule[0].abort_incomplete_multipart_upload[0].days_after_initiation == 1 &&
      aws_s3_bucket_lifecycle_configuration.backups.rule[1].expiration[0].expired_object_delete_marker
    )
    error_message = "a backup expires after 30 days and is gone 7 days later; failed uploads go after a day"
  }
  assert {
    condition = jsondecode(aws_iam_role_policy.backups.policy).Statement == [
      {
        Sid      = "PutAndGetTheDemoBackups"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:GetObject", "s3:AbortMultipartUpload"]
        Resource = ["${aws_s3_bucket.backups.arn}/demo/*"]
      },
      {
        Sid       = "ListTheDemoBackups"
        Effect    = "Allow"
        Action    = ["s3:ListBucket"]
        Resource  = [aws_s3_bucket.backups.arn]
        Condition = { StringLike = { "s3:prefix" = ["demo/*"] } }
      },
    ]
    error_message = "the instance may put, get and list backups under its prefix, and nothing more"
  }
  assert {
    condition     = !strcontains(lower(aws_iam_role_policy.backups.policy), "delete") && aws_iam_role_policy.backups.role == aws_iam_role.instance.id
    error_message = "the instance role cannot delete a backup"
  }

  # --- a running instance is set up in place ---------------------------------------
  assert {
    condition = (
      length([for f in yamldecode(aws_instance.demo.user_data).write_files : f.path if strcontains(f.path, "backup-s3")]) == 0
      && !contains(flatten(yamldecode(aws_instance.demo.user_data).runcmd), "--backup-command")
    )
    error_message = "without backups_from_first_boot the user data is as before backups existed, so adding them replaces no instance"
  }
  assert {
    condition = alltrue([for needle in [
      "BACKUP_BUCKET=%s", "'inbox-core-demo-backups-123456789012' 'demo'", "/opt/inbox-core/deploy/gitops/enable-backups.sh --backup-command /usr/local/libexec/inbox-core/backup-s3",
      "install -m 0755 /opt/inbox-core/deploy/aws/files/backup-s3.sh /usr/local/libexec/inbox-core/backup-s3", "inbox-core-deploy backup",
    ] : strcontains(output.backup_setup, needle)])
    error_message = "backup_setup installs the S3 command, names the bucket and prefix, and turns the timer on"
  }
}

run "backups_from_first_boot" {
  command = plan

  variables {
    backups_from_first_boot = true
  }

  assert {
    condition = alltrue([for needle in [
      "BACKUP_BUCKET=inbox-core-demo-backups-123456789012", "BACKUP_PREFIX=demo", "AWS_REGION=ap-southeast-2",
    ] : strcontains(one([for f in yamldecode(aws_instance.demo.user_data).write_files : f.content if f.path == "/etc/inbox-core/backup-s3.conf"]), needle)])
    error_message = "the host is told the bucket, the prefix and the region"
  }
  assert {
    condition     = one([for f in yamldecode(aws_instance.demo.user_data).write_files : f.content if f.path == "/usr/local/libexec/inbox-core/backup-s3"]) == filebase64("files/backup-s3.sh")
    error_message = "the host gets deploy/aws/files/backup-s3.sh as its backup command"
  }
  assert {
    condition = anytrue([for i, arg in yamldecode(aws_instance.demo.user_data).runcmd[5] :
      arg == "--backup-command" && try(yamldecode(aws_instance.demo.user_data).runcmd[5][i + 1], "") == "/usr/local/libexec/inbox-core/backup-s3"
    ])
    error_message = "the bootstrap sets up the scheduled backups"
  }
}

run "backup_retention_is_checked" {
  command = plan

  variables {
    backup_retention_days = 0
  }

  expect_failures = [var.backup_retention_days]
}
