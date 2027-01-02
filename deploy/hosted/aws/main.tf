# One instance, reachable only through Session Manager and the tunnel, that runs
# the shared Chatwoot and one inbox-core service per client. Its user data
# names only where to read settings and never changes when a client is added,
# paused or removed: no client, mode, model key or client host name is in it
# and no resource here exists per client (docs/hosted.md).

locals {
  ami_parameter = coalesce(var.ami_ssm_parameter,
  "/aws/service/canonical/ubuntu/server/24.04/stable/current/${var.architecture}/hvm/ebs-gp3/ami-id")

  client_key_parameter = coalesce(var.client_key_parameter, "${var.parameter_prefix}/client-repo-deploy-key")

  user_data = templatefile("${path.module}/templates/cloud-init.yaml.tftpl", {
    region               = var.region
    repository_url       = var.repository_url
    tag_pattern          = var.tag_pattern
    parameter_prefix     = var.parameter_prefix
    client_repository    = var.client_repository
    client_key_parameter = local.client_key_parameter
    deploy_interval      = var.deploy_interval
  })

  # The installation-wide host settings (not a client's): where the stack is
  # reached and what the host needs to know to start. The tunnel is on.
  host_settings = merge(var.host_settings, {
    DOMAIN    = var.client_domain
    CHAT_HOST = var.chat_host
    # Where the agent keeps backups; the bucket is the one in backup.tf.
    BACKUP_BUCKET = local.backup_bucket
  })
}

data "aws_ssm_parameter" "ami" {
  name = local.ami_parameter
}

# Written once; their values are yours afterwards, so changing one in Parameter
# Store is never undone by an apply and changes nothing on the instance.
resource "aws_ssm_parameter" "host_settings" {
  #checkov:skip=CKV2_AWS_34:host settings are not secret, and a plain String reads as it is in the console where it is changed
  for_each = local.host_settings

  name        = "${var.parameter_prefix}/host/${each.key}"
  description = "inbox-core hosted: the host setting ${each.key} (not secret)"
  type        = "String"
  value       = each.value

  lifecycle {
    ignore_changes = [value]
  }
}

# The one secret among the host settings that Terraform writes: where VN Labs
# reads outcomes and host alerts. The agent reads it each time it has something
# to say, so a new value needs no restart.
resource "aws_ssm_parameter" "alert_url" {
  #checkov:skip=CKV_AWS_337:the AWS managed key for SSM is enough for one webhook; a customer key costs a dollar a month
  count = var.alert_url_version > 0 ? 1 : 0

  name        = "${var.parameter_prefix}/host/ALERT_URL"
  description = "inbox-core hosted: VN Labs' alert webhook (written by Terraform)"
  type        = "SecureString"
  value_wo    = var.alert_url
  # A write-only value is not compared: only a new version writes it again.
  value_wo_version = var.alert_url_version
  # The first apply takes over a parameter made by hand. Importing it would
  # store its value in the state.
  overwrite = true

  lifecycle {
    # An update that does not write a new version makes the provider read the
    # value back into the state, so nothing but a new version updates it.
    ignore_changes = [description, tags, tags_all]
  }
}

resource "aws_instance" "host" {
  #checkov:skip=CKV_AWS_88:the public address is for outbound traffic only (no inbound rule); a NAT gateway would cost more than the instance
  ami                         = data.aws_ssm_parameter.ami.insecure_value
  instance_type               = var.instance_type
  subnet_id                   = aws_subnet.host.id
  vpc_security_group_ids      = [aws_security_group.instance.id]
  iam_instance_profile        = aws_iam_instance_profile.instance.name
  associate_public_ip_address = true # outbound only: the security group has no inbound rule
  ebs_optimized               = true
  monitoring                  = false #checkov:skip=CKV_AWS_126:one-minute metrics cost extra and nothing reads them

  user_data                   = local.user_data
  user_data_replace_on_change = true

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 1          # containers (one hop further) cannot reach the instance's credentials
    instance_metadata_tags      = "disabled"
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.root_volume_size_gb
    encrypted             = true
    delete_on_termination = true
  }

  credit_specification {
    cpu_credits = var.cpu_credits
  }

  tags = { Name = var.name }

  # The first run reads the tunnel's token, so the instance boots only once it
  # is in Parameter Store.
  depends_on = [aws_ssm_parameter.tunnel_token, aws_ssm_parameter.host_settings]

  lifecycle {
    # A newer Ubuntu image is not a reason to replace the running host; it gets
    # security updates in place.
    ignore_changes = [ami]
  }
}
