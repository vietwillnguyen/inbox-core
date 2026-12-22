output "instance_id" {
  description = "The demo instance."
  value       = aws_instance.demo.id
}

output "region" {
  description = "Where everything is."
  value       = var.region
}

output "shell" {
  description = "A root shell on the instance, through Session Manager (needs the Session Manager plugin)."
  value       = "aws ssm start-session --region ${var.region} --target ${aws_instance.demo.id}"
}

output "hostnames" {
  description = "The public host names the tunnel must serve, each to http://proxy:80."
  value       = local.hostnames
}

output "secret_parameters" {
  description = "The SecureString parameters the instance needs at every deploy."
  value       = { for key, name in var.secret_parameters : key => "${var.parameter_prefix}/${name}" }
}

output "models_parameter" {
  description = "The parameter that holds the model routes in order (DEMO_MODELS), such as gemini,openrouter. Change it in Parameter Store, then run sudo inbox-core-deploy reload-models on the instance (docs/aws.md)."
  value       = aws_ssm_parameter.models.name
}

output "parameters_to_create" {
  description = "The SecureString parameters you create by hand: all of secret_parameters except the tunnel token when Terraform writes it (manage_cloudflare)."
  value = { for key, name in var.secret_parameters : key => "${var.parameter_prefix}/${name}"
  if !(var.manage_cloudflare && key == "DEMO_TUNNEL_TOKEN") }
}

output "optional_parameters" {
  description = "The SecureString parameters the instance reads when they exist: the model keys (GEMINI_API_KEY, OPENROUTER_API_KEY; create the key of every route in the models parameter), DEMO_ALERT_URL, the Discord webhook for alerts, GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET, the Google sign-in client for the Gmail inbox, and DEMO_SMTP_PASSWORD, the Resend API key Chatwoot sends email with. Create them by hand whenever you like; no apply is needed."
  value       = { for key, name in local.optional_by_name : key => "${var.parameter_prefix}/${name}" }
}

output "backup_bucket" {
  description = "The bucket the backups go to, under the prefix demo/."
  value       = aws_s3_bucket.backups.bucket
}

output "backup_setup" {
  description = "Run once in a shell on a running instance (docs/aws.md#backups), as root, to back it up every six hours without replacing it. An instance made with backups_from_first_boot needs none of it."
  value       = <<-EOT
    install -d -m 0755 /usr/local/libexec/inbox-core
    install -m 0755 /opt/inbox-core/deploy/aws/files/backup-s3.sh /usr/local/libexec/inbox-core/backup-s3
    printf 'AWS_REGION=%s\nBACKUP_BUCKET=%s\nBACKUP_PREFIX=%s\n' '${var.region}' '${aws_s3_bucket.backups.bucket}' '${local.backup_prefix}' > /etc/inbox-core/backup-s3.conf
    chmod 0600 /etc/inbox-core/backup-s3.conf
    /opt/inbox-core/deploy/gitops/enable-backups.sh --backup-command /usr/local/libexec/inbox-core/backup-s3
    inbox-core-deploy backup
  EOT
}

output "settings_setup" {
  description = "Run once in a shell on a running instance (docs/aws.md, Change the model from the console), as root, after terraform apply has given the instance role write access to the model settings, so the console can reorder the routes and replace a key without replacing the instance."
  value       = <<-EOT
    install -d -m 0755 /usr/local/libexec/inbox-core
    install -m 0755 /opt/inbox-core/deploy/aws/files/ssm-settings.py /usr/local/libexec/inbox-core/ssm-settings
    printf 'AWS_REGION=%s\nPARAMETER_PREFIX=%s\nMODELS_PARAMETER=%s\nGEMINI_PARAMETER=%s\nOPENROUTER_PARAMETER=%s\n' '${var.region}' '${var.parameter_prefix}' '${var.models_parameter}' '${local.model_setting_names[1]}' '${local.model_setting_names[2]}' > /etc/inbox-core/ssm-settings.conf
    chmod 0600 /etc/inbox-core/ssm-settings.conf
    /opt/inbox-core/deploy/gitops/enable-settings.sh --settings-command /usr/local/libexec/inbox-core/ssm-settings
    inbox-core-deploy redeploy
  EOT
}

output "tunnel_id" {
  description = "The Cloudflare tunnel (manage_cloudflare only)."
  value       = var.manage_cloudflare ? cloudflare_zero_trust_tunnel_cloudflared.demo[0].id : null
}

output "addresses" {
  description = "Everything to open once the first deploy is done, and where the sign-in is kept (never the password itself). On the instance, demo.sh urls prints the same with the exact report links."
  value = {
    visitor_page      = "https://${var.demo_domain}"
    owner_dashboard   = "https://${var.demo_chat_host}"
    reports           = "https://${var.demo_chat_host}/app/accounts/1/reports/overview"
    bot_reports       = "https://${var.demo_chat_host}/app/accounts/1/reports/bot"
    draft_tab         = "https://${var.demo_bot_host}/tab"
    dashboard_sign_in = "sudo cat /opt/inbox-core/deploy/demo/.local/people.env, in the shell"
    every_address     = "sudo DEMO_ENV_FILE=/etc/inbox-core/demo.env /opt/inbox-core/deploy/demo/demo.sh urls, in the shell"
    deploy_log        = "sudo journalctl -u inbox-core-deploy, in the shell: each deploy ends with the same list"
  }
}
