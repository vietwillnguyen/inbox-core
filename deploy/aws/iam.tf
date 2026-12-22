# The instance's role: Systems Manager's managed-instance policy (Session
# Manager shell, no SSH) and read access to the demo's named parameters only, and write access to the
# route order and the two model keys (the console's model changes).

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  parameter_arns = sort([for name in distinct(concat(values(local.required_parameters), values(var.optional_secret_parameters))) :
    "arn:${data.aws_partition.current.partition}:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:parameter${var.parameter_prefix}/${name}"
  ])

  # The only parameters the console may write: the route order and the Gemini and
  # OpenRouter keys, by the names the bundle already reads them from.
  model_setting_names = [
    var.models_parameter,
    lookup(var.optional_secret_parameters, "GEMINI_API_KEY", "gemini-api-key"),
    lookup(var.optional_secret_parameters, "OPENROUTER_API_KEY", "openrouter-api-key"),
  ]
  model_setting_arns = sort([for name in local.model_setting_names :
    "arn:${data.aws_partition.current.partition}:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:parameter${var.parameter_prefix}/${name}"
  ])
}

resource "aws_iam_role" "instance" {
  name        = "${var.name}-instance"
  description = "inbox-core demo instance: Session Manager and the demo's secrets, nothing else"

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
# the role reads the demo's parameters and no other, whatever else is in the account.
resource "aws_iam_role_policy" "read_secrets" {
  name = "read-demo-secrets"
  role = aws_iam_role.instance.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ReadTheDemoSecrets"
        Effect   = "Allow"
        Action   = ["ssm:GetParameter", "ssm:GetParameters"]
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

# The console changes the model at run time through the host's settings broker
# (files/ssm-settings.py, docs/aws.md): the role may write exactly the route
# order and the two model keys, and nothing else. The broker, not the inbox-core
# service container, holds this permission; the other parameters stay read-only.
resource "aws_iam_role_policy" "write_model_settings" {
  name = "write-model-settings"
  role = aws_iam_role.instance.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "WriteTheRoutesAndTheTwoModelKeys"
      Effect   = "Allow"
      Action   = ["ssm:PutParameter"]
      Resource = local.model_setting_arns
    }]
  })
}

resource "aws_iam_instance_profile" "instance" {
  name = "${var.name}-instance"
  role = aws_iam_role.instance.name
}
