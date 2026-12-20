# The instance's role: Systems Manager's managed-instance policy (Session
# Manager shell, no SSH) and read access to everything under the parameter
# prefix and nothing else in the account. A client is added by writing its
# parameters under the prefix, so the policy never changes with a client.

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  parameter_arn_prefix = "arn:${data.aws_partition.current.partition}:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:parameter${var.parameter_prefix}"
  # The prefix itself, for listing it, and everything under it.
  parameter_arns = [local.parameter_arn_prefix, "${local.parameter_arn_prefix}/*"]
}

resource "aws_iam_role" "instance" {
  name        = "${var.name}-instance"
  description = "inbox-core hosted instance: Session Manager and the parameters under ${var.parameter_prefix}, nothing else"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "ssm_core" {
  role       = aws_iam_role.instance.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

# AmazonSSMManagedInstanceCore itself allows ssm:GetParameter and
# ssm:GetParameters on every parameter. The explicit deny below overrides it, so
# the role reads the stack's parameters and no other, whatever else is in the account.
resource "aws_iam_role_policy" "read_parameters" {
  name = "read-hosted-parameters"
  role = aws_iam_role.instance.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ReadTheHostedParameters"
        Effect   = "Allow"
        Action   = ["ssm:GetParameter", "ssm:GetParameters", "ssm:GetParametersByPath"]
        Resource = local.parameter_arns
      },
      {
        Sid         = "ReadNoOtherParameter"
        Effect      = "Deny"
        Action      = ["ssm:GetParameter", "ssm:GetParameters", "ssm:GetParametersByPath", "ssm:GetParameterHistory"]
        NotResource = local.parameter_arns
      },
    ]
  })
}

resource "aws_iam_instance_profile" "instance" {
  name = "${var.name}-instance"
  role = aws_iam_role.instance.name
}
