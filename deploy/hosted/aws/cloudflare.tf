# The tunnel, its two kinds of public host name pointing at the stack's proxy,
# and their DNS records: the chat host, and one wildcard under client_domain
# that covers every client's tab. A client is added with no DNS or tunnel
# change, because its host name is already inside the wildcard. The proxy
# routes by host name; anything it has no route for gets 404.
#
# The tunnel's token is read by Terraform and written to Parameter Store, so it
# is in the Terraform state (encrypted, private, versioned bucket).

resource "cloudflare_zero_trust_tunnel_cloudflared" "host" {
  account_id = var.cloudflare_account_id
  name       = var.name
  config_src = "cloudflare"
}

resource "cloudflare_zero_trust_tunnel_cloudflared_config" "host" {
  account_id = var.cloudflare_account_id
  tunnel_id  = cloudflare_zero_trust_tunnel_cloudflared.host.id

  config = {
    ingress = [
      { hostname = var.chat_host, service = "http://proxy:80" },
      { hostname = "*.${var.client_domain}", service = "http://proxy:80" },
      { service = "http_status:404" },
    ]
  }
}

resource "cloudflare_dns_record" "chat" {
  zone_id = var.cloudflare_zone_id
  name    = var.chat_host
  type    = "CNAME"
  content = "${cloudflare_zero_trust_tunnel_cloudflared.host.id}.cfargotunnel.com"
  proxied = true
  ttl     = 1
  comment = "inbox-core hosted chat, through the ${var.name} tunnel"
}

resource "cloudflare_dns_record" "clients" {
  zone_id = var.cloudflare_zone_id
  name    = "*.${var.client_domain}"
  type    = "CNAME"
  content = "${cloudflare_zero_trust_tunnel_cloudflared.host.id}.cfargotunnel.com"
  proxied = true
  ttl     = 1
  comment = "inbox-core hosted: every client's tab, through the ${var.name} tunnel"
}

data "cloudflare_zero_trust_tunnel_cloudflared_token" "host" {
  account_id = var.cloudflare_account_id
  tunnel_id  = cloudflare_zero_trust_tunnel_cloudflared.host.id
}

resource "aws_ssm_parameter" "tunnel_token" {
  #checkov:skip=CKV_AWS_337:the AWS managed key for SSM is enough for one token; a customer key costs a dollar a month
  name        = "${var.parameter_prefix}/installation/TUNNEL_TOKEN"
  description = "inbox-core hosted: the Cloudflare tunnel's token (written by Terraform)"
  type        = "SecureString"
  value_wo    = data.cloudflare_zero_trust_tunnel_cloudflared_token.host.token
  # A write-only value is not compared, so the version is what tells Terraform
  # to write it again. Bump it to rewrite the token by hand.
  value_wo_version = 1

  lifecycle {
    # A new tunnel has a new token; without this the parameter would keep the
    # old tunnel's token, because value_wo_version did not change.
    replace_triggered_by = [cloudflare_zero_trust_tunnel_cloudflared.host]
  }
}
