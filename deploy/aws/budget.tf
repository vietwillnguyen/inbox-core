# The cost guard: one monthly budget for the whole account, mailing at 80% and
# 100% of actual spend and when the month is forecast to pass 100%. It alerts;
# it does not stop anything (docs/aws.md says how to stop the instance).
#
# AWS Budgets is global, not regional (its API endpoint is in us-east-1), so the
# budget is allowed in an account limited to ap-southeast-2. The provider picks
# that endpoint itself; nothing here names us-east-1.

resource "aws_budgets_budget" "monthly" {
  name         = "${var.name}-monthly"
  budget_type  = "COST"
  limit_amount = format("%.2f", var.budget_limit_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  dynamic "notification" {
    for_each = [
      { type = "ACTUAL", threshold = 80 },
      { type = "ACTUAL", threshold = 100 },
      { type = "FORECASTED", threshold = 100 },
    ]
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value.threshold
      threshold_type             = "PERCENTAGE"
      notification_type          = notification.value.type
      subscriber_email_addresses = [var.budget_email]
    }
  }
}
