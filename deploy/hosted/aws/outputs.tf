output "instance_id" {
  description = "The host instance."
  value       = aws_instance.host.id
}

output "region" {
  description = "Where everything is."
  value       = var.region
}

output "shell" {
  description = "A root shell on the instance, through Session Manager (needs the Session Manager plugin)."
  value       = "aws ssm start-session --region ${var.region} --target ${aws_instance.host.id}"
}

output "parameter_prefix" {
  description = "Where the stack's settings and secrets are: host/NAME (settings), installation/NAME (Meta, Google, the mail sender), clients/CLIENT/NAME (a client's model key and gateway settings)."
  value       = var.parameter_prefix
}

output "client_key_parameter" {
  description = "The SecureString parameter you create by hand with the read-only deploy key of the client repository."
  value       = local.client_key_parameter
}

output "client_hosts" {
  description = "What the tunnel and DNS serve: the chat host and the wildcard every client's tab host name is one label under."
  value       = { chat = var.chat_host, clients = "*.${var.client_domain}" }
}

output "backup_bucket" {
  description = "The private bucket the instance may write backups to, under the hosted/ prefix."
  value       = aws_s3_bucket.backups.id
}

output "user_data_sha256" {
  description = "A digest of the rendered user data. It changes only when a place to read settings changes, never when a client is added, paused or removed: compare it across plans."
  value       = sha256(local.user_data)
}

output "alert_url_parameter" {
  description = "The SecureString parameter holding VN Labs' alert webhook; null while alert_url_version is 0, when the host sends VN Labs no alert."
  value       = one(aws_ssm_parameter.alert_url[*].name)
}
