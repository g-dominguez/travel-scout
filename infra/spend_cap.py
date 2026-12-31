"""The spend cap (issue #12): an AWS Budget for the monthly cap that emails
the Planner at 80%, and what the jobs need to read their spend.

The Engine counts AWS spend from this budget plus Firecrawl credits kept on
the table (see `travel_scout.aws_spend` and `travel_scout.spend`). The
budget itself sees only AWS costs, so its 80% email doesn't include
Firecrawl; the switch at 100% does.

The budget counts only costs tagged COST_TAG (issue #73), not the whole
account, which other projects share. The stack puts the tag on every
resource it makes, and Bedrock calls go through a tagged application
inference profile so they carry it too. AWS counts a tag only once it is
activated as a cost allocation tag, a one-time step outside the stack
(docs/deploy.md).
"""

from aws_cdk import Annotations, Stack
from aws_cdk import aws_budgets as budgets
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from constructs import Construct

from travel_scout.aws_spend import (
    BUDGET_ACCOUNT_VARIABLE,
    BUDGET_NAME_VARIABLE,
    SPEND_CAP_VARIABLE,
    USD_PER_CREDIT_VARIABLE,
)

ALARM_AT_PERCENT = 80

COST_TAG_KEY = "Project"
COST_TAG_VALUE = "travel-scout"


class SpendCap(Construct):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        budget_name: str,
        cap_usd: str,
        firecrawl_usd_per_credit: str,
        alarm_email: str,
        table: dynamodb.ITable,
        metered: list[lambda_.Function],
        firecrawl_users: list[lambda_.Function],
    ) -> None:
        """`metered` are the jobs the switch can stop, which read the spend.
        `firecrawl_users` also keep the Firecrawl credits they spend."""
        super().__init__(scope, construct_id)
        stack = Stack.of(self)

        notifications = []
        if alarm_email:
            notifications.append(
                budgets.CfnBudget.NotificationWithSubscribersProperty(
                    notification=budgets.CfnBudget.NotificationProperty(
                        notification_type="ACTUAL",
                        comparison_operator="GREATER_THAN",
                        threshold=ALARM_AT_PERCENT,
                        threshold_type="PERCENTAGE",
                    ),
                    subscribers=[
                        budgets.CfnBudget.SubscriberProperty(
                            subscription_type="EMAIL", address=alarm_email
                        )
                    ],
                )
            )
        else:
            Annotations.of(self).add_warning_v2(
                "travel-scout:no-spend-alarm-email",
                "plannerEmail isn't set, so the budget has no 80% alarm email. "
                "Pass -c plannerEmail=... to deploy it with one.",
            )

        self.budget = budgets.CfnBudget(
            self,
            "Budget",
            budget=budgets.CfnBudget.BudgetDataProperty(
                budget_name=budget_name,
                budget_type="COST",
                time_unit="MONTHLY",
                budget_limit=budgets.CfnBudget.SpendProperty(
                    amount=float(cap_usd), unit="USD"
                ),
                # Only Scout's costs. CostFilters rather than FilterExpression,
                # which can't be combined with CostTypes.
                cost_filters={"TagKeyValue": [f"user:{COST_TAG_KEY}${COST_TAG_VALUE}"]},
                # Usage before credits and refunds, so promotional credits
                # don't hide what the project really costs.
                cost_types=budgets.CfnBudget.CostTypesProperty(
                    include_credit=False, include_refund=False
                ),
            ),
            notifications_with_subscribers=notifications or None,
        )

        budget_arn = f"arn:{stack.partition}:budgets::{stack.account}:budget/{budget_name}"
        for function in metered:
            function.add_environment(BUDGET_NAME_VARIABLE, budget_name)
            function.add_environment(BUDGET_ACCOUNT_VARIABLE, stack.account)
            function.add_environment(SPEND_CAP_VARIABLE, cap_usd)
            function.add_environment(USD_PER_CREDIT_VARIABLE, firecrawl_usd_per_credit)
            # DescribeBudget is authorized by budgets:ViewBudget on the budget
            # and aws-portal:ViewBilling, per the Service Authorization
            # Reference. aws-portal actions take no resource.
            function.add_to_role_policy(
                iam.PolicyStatement(actions=["budgets:ViewBudget"], resources=[budget_arn])
            )
            function.add_to_role_policy(
                iam.PolicyStatement(actions=["aws-portal:ViewBilling"], resources=["*"])
            )
        for function in firecrawl_users:
            # Credits are added with an atomic ADD on one item per month.
            function.add_to_role_policy(
                iam.PolicyStatement(
                    actions=["dynamodb:UpdateItem"], resources=[table.table_arn]
                )
            )
