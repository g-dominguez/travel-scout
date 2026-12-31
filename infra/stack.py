"""The Travel Scout stack (ADR 0003): one DynamoDB table and the scheduled
jobs that call the Engine.

- Search picks: once a day, just after the call budget resets at midnight UTC
- Searches: every few minutes through the day, within the call budget
- Build Proposals: every hour; the Engine skips Briefs whose inputs haven't changed
- Alerts: every few minutes, emails new Proposals and weekly summaries through
  SES (only when a Planner email is configured)

Each job is one Lambda with its own role, granted only what its Engine
operation touches. The seats.aero and Firecrawl keys stay in Secrets Manager;
the Lambdas get the secret names and read the values at run time.

Every resource carries COST_TAG, so Cost Explorer can show how much of the
account's spend is Scout's (issue #73). The model is called through an
application inference profile that carries it too. The spend cap itself
still counts the whole account.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from aws_cdk import Annotations, CfnOutput, Duration, RemovalPolicy, Stack, Tags
from aws_cdk import aws_bedrock as bedrock
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_ses as ses
from constructs import Construct

from chat import WebApp, add_chat
from spend_cap import SpendCap
from travel_scout.aws_spend import DEFAULT_BUDGET_NAME
from travel_scout.bedrock import DEFAULT_MODEL_ID, MODEL_ID_VARIABLE
from travel_scout.engine import MONTHLY_SPEND_CAP_USD
from travel_scout.eventbridge import BUSY_RULES_VARIABLE
from travel_scout.dynamodb import PARTITION_KEY, SORT_KEY, TABLE_VARIABLE, TTL_ATTRIBUTE
from travel_scout.hosted import (
    APP_URL_VARIABLE,
    FIRECRAWL_SECRET_VARIABLE,
    PLANNER_EMAIL_VARIABLE,
    SEATS_AERO_SECRET_VARIABLE,
    SENDER_EMAIL_VARIABLE,
)
from travel_scout.spend import FIRECRAWL_USD_PER_CREDIT_PLACEHOLDER

SOURCE = Path(__file__).resolve().parent.parent / "src"

# Cross-Region inference profile IDs start with a geography, e.g. "us.".
PROFILE_GEOGRAPHIES = ("us", "eu", "apac", "jp", "au", "ca", "us-gov", "global")

# Activated once as a cost allocation tag (docs/deploy.md).
COST_TAG_KEY = "Project"
COST_TAG_VALUE = "travel-scout"


@dataclass(frozen=True)
class Settings:
    """What the stack is configured with, from CDK context (see cdk.json)."""

    seats_aero_secret_name: str = "travel-scout/seats-aero-api-key"
    firecrawl_secret_name: str = "travel-scout/firecrawl-api-key"
    model_id: str = DEFAULT_MODEL_ID
    planner_email: str = ""
    app_url: str = ""
    search_every_minutes: int = 2
    build_proposals_every_minutes: int = 60
    # The chat (issue #14)
    web_dist: str = ""  # the built page; "" means web/dist (`npm --prefix web run build`)
    login_domain_prefix: str = ""  # "" means travel-scout-{account}
    dev_url: str = ""  # e.g. http://localhost:5173 to sign in from a local page
    # Email (issue #13). The From address; empty means the Planner's own.
    sender_email: str = ""
    # False when the sender was verified in SES outside this stack.
    manage_sender_identity: bool = True
    send_alerts_every_minutes: int = 10
    # Spend cap (issue #12). Dollar amounts are strings, read as decimals.
    monthly_spend_cap_usd: str = str(MONTHLY_SPEND_CAP_USD)
    firecrawl_usd_per_credit: str = str(FIRECRAWL_USD_PER_CREDIT_PLACEHOLDER)
    budget_name: str = DEFAULT_BUDGET_NAME

    @classmethod
    def from_context(cls, node) -> "Settings":
        def get(key: str, default):
            value = node.try_get_context(key)
            return default if value is None else type(default)(value)

        d = cls()
        return cls(
            seats_aero_secret_name=get("seatsAeroSecretName", d.seats_aero_secret_name),
            firecrawl_secret_name=get("firecrawlSecretName", d.firecrawl_secret_name),
            model_id=get("modelId", d.model_id),
            planner_email=get("plannerEmail", d.planner_email),
            app_url=get("appUrl", d.app_url),
            search_every_minutes=get("searchEveryMinutes", d.search_every_minutes),
            build_proposals_every_minutes=get(
                "buildProposalsEveryMinutes", d.build_proposals_every_minutes
            ),
            login_domain_prefix=get("loginDomainPrefix", d.login_domain_prefix),
            dev_url=get("devUrl", d.dev_url),
            sender_email=get("senderEmail", d.sender_email),
            manage_sender_identity=_flag(
                node.try_get_context("manageSenderIdentity"), d.manage_sender_identity
            ),
            send_alerts_every_minutes=get(
                "sendAlertsEveryMinutes", d.send_alerts_every_minutes
            ),
            monthly_spend_cap_usd=get("monthlySpendCapUsd", d.monthly_spend_cap_usd),
            firecrawl_usd_per_credit=get(
                "firecrawlUsdPerCredit", d.firecrawl_usd_per_credit
            ),
            budget_name=get("budgetName", d.budget_name),
        )


class TravelScoutStack(Stack):
    def __init__(
        self, scope: Construct, construct_id: str, *, settings: Settings, **kwargs
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        # Scout's share of the account's costs, in Cost Explorer.
        Tags.of(self).add(COST_TAG_KEY, COST_TAG_VALUE)

        self.table = dynamodb.Table(
            self,
            "Table",
            partition_key=dynamodb.Attribute(
                name=PARTITION_KEY, type=dynamodb.AttributeType.STRING
            ),
            sort_key=dynamodb.Attribute(name=SORT_KEY, type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            time_to_live_attribute=TTL_ATTRIBUTE,
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True
            ),
            # Briefs and the search record outlive the stack.
            removal_policy=RemovalPolicy.RETAIN,
        )

        seats_aero_key = secretsmanager.Secret.from_secret_name_v2(
            self, "SeatsAeroApiKey", settings.seats_aero_secret_name
        )
        firecrawl_key = secretsmanager.Secret.from_secret_name_v2(
            self, "FirecrawlApiKey", settings.firecrawl_secret_name
        )

        self.model_profile = self._add_model_profile(settings.model_id)

        code = lambda_.Code.from_asset(
            str(SOURCE), exclude=["**/__pycache__", "**/*.pyc", "*.egg-info"]
        )
        # The chat page; its URL is the app URL unless one is configured.
        self.web = WebApp(self, "Web")
        environment = {
            TABLE_VARIABLE: self.table.table_name,
            SEATS_AERO_SECRET_VARIABLE: settings.seats_aero_secret_name,
            FIRECRAWL_SECRET_VARIABLE: settings.firecrawl_secret_name,
            # The profile's ARN works wherever a model ID does.
            MODEL_ID_VARIABLE: self.model_profile.attr_inference_profile_arn,
            PLANNER_EMAIL_VARIABLE: settings.planner_email,
            APP_URL_VARIABLE: settings.app_url or self.web.url,
        }

        def job(
            name: str,
            handler: str,
            description: str,
            timeout_minutes: int,
            max_wait_minutes: int,
        ):
            log_group = logs.LogGroup(
                self,
                f"{name}Logs",
                retention=logs.RetentionDays.ONE_MONTH,
                removal_policy=RemovalPolicy.DESTROY,
            )
            function = lambda_.Function(
                self,
                name,
                description=description,
                runtime=lambda_.Runtime.PYTHON_3_13,
                architecture=lambda_.Architecture.ARM_64,
                code=code,
                handler=f"travel_scout.handlers.{handler}",
                memory_size=512,
                timeout=Duration.minutes(timeout_minutes),
                environment=environment,
                log_group=log_group,
                # One run at a time, so two runs can't both spend the same
                # calls from the budget.
                reserved_concurrent_executions=1,
                # A failed run isn't retried; the next scheduled run tries again.
                retry_attempts=0,
                # A run that waits behind another longer than this is dropped
                # rather than piling up.
                max_event_age=Duration.minutes(max_wait_minutes),
            )
            self._grant_table(function)
            return function

        self.pick_searches = job(
            "PickSearches",
            "pick_searches",
            "Travel Scout - picks each running Brief's searches for the day",
            timeout_minutes=10,
            max_wait_minutes=60,
        )
        self._grant_model(self.pick_searches)

        self.run_searches = job(
            "RunSearches",
            "run_searches",
            "Travel Scout - runs due award and cash searches within their budgets",
            timeout_minutes=5,
            max_wait_minutes=1,
        )
        seats_aero_key.grant_read(self.run_searches)
        # Cash Briefs' fares come from Google Flights through Firecrawl.
        firecrawl_key.grant_read(self.run_searches)

        self.build_proposals = job(
            "BuildProposals",
            "build_proposals",
            "Travel Scout - builds Proposals and prices Positioning",
            timeout_minutes=15,
            max_wait_minutes=30,
        )
        self._grant_model(self.build_proposals)
        # Positioning tries award flights before cash fares.
        seats_aero_key.grant_read(self.build_proposals)
        firecrawl_key.grant_read(self.build_proposals)

        events.Rule(
            self,
            "PickSearchesDaily",
            description="Travel Scout - search picks once a day after midnight UTC",
            schedule=events.Schedule.cron(minute="5", hour="0"),
            targets=[targets.LambdaFunction(self.pick_searches, retry_attempts=0)],
        )
        # The busy jobs' rules: approving a Brief turns them on, and the
        # daily search picks run turns them off when no Brief is running
        # (issue #43). PickSearchesDaily is never among them.
        self.busy_rules: list[events.Rule] = []
        self.busy_rules.append(events.Rule(
            self,
            "RunSearchesThroughTheDay",
            description="Travel Scout - due searches through the day",
            schedule=events.Schedule.rate(Duration.minutes(settings.search_every_minutes)),
            targets=[targets.LambdaFunction(self.run_searches, retry_attempts=0)],
        ))
        self.busy_rules.append(events.Rule(
            self,
            "BuildProposalsRegularly",
            description="Travel Scout - rebuild Proposals when results change",
            schedule=events.Schedule.rate(
                Duration.minutes(settings.build_proposals_every_minutes)
            ),
            targets=[targets.LambdaFunction(self.build_proposals, retry_attempts=0)],
        ))

        self.chat = add_chat(
            self,
            settings=settings,
            web=self.web,
            code=code,
            environment=environment,
            seats_aero_key=seats_aero_key,
            firecrawl_key=firecrawl_key,
        )
        self.send_alerts = self._add_email(settings, job)
        self._let_switch_busy_rules()

        # --- Spend cap (issue #12) -------------------------------------------
        self.spend_cap = SpendCap(
            self,
            "SpendCap",
            budget_name=settings.budget_name,
            cap_usd=_usd(settings.monthly_spend_cap_usd, "monthlySpendCapUsd"),
            firecrawl_usd_per_credit=_usd(
                settings.firecrawl_usd_per_credit, "firecrawlUsdPerCredit"
            ),
            alarm_email=settings.planner_email,
            table=self.table,
            # The chat stops reading messages with the model at the cap.
            metered=[self.pick_searches, self.build_proposals, self.chat],
            # The chat spends credits looking up cities for Cash Briefs, and
            # the search job searching their fares.
            firecrawl_users=[self.run_searches, self.build_proposals, self.chat],
        )

        CfnOutput(self, "TableName", value=self.table.table_name)
        for name, function in (
            ("PickSearchesFunction", self.pick_searches),
            ("RunSearchesFunction", self.run_searches),
            ("BuildProposalsFunction", self.build_proposals),
            *([("SendAlertsFunction", self.send_alerts)] if self.send_alerts else []),
        ):
            CfnOutput(self, name, value=function.function_name)
            CfnOutput(self, f"{name}Logs", value=function.log_group.log_group_name)

    def _add_email(self, settings: Settings, job) -> lambda_.Function | None:
        """The alerts job, its SES sender identity and its send permission.
        Left out, with a warning, until a Planner email is configured."""
        if not settings.planner_email:
            Annotations.of(self).add_warning_v2(
                "travel-scout:no-planner-email",
                "No plannerEmail in context, so no alerts job or SES identity. "
                "Set -c plannerEmail=... to send alerts (docs/deploy.md).",
            )
            return None
        sender = settings.sender_email or settings.planner_email

        if settings.manage_sender_identity:
            # Creating it makes SES email a verification link to the sender.
            ses.EmailIdentity(self, "SenderIdentity", identity=ses.Identity.email(sender))

        function = job(
            "SendAlerts",
            "send_alerts",
            "Travel Scout - emails new Proposals and weekly summaries",
            timeout_minutes=2,
            max_wait_minutes=10,
        )
        function.add_environment(SENDER_EMAIL_VARIABLE, sender)
        # identity/* with the From address pinned by condition, as in AWS's SES
        # getting-started policy: the send is allowed whichever verified
        # identity (this address, or its domain) covers the sender.
        function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ses:SendEmail"],
                resources=[
                    f"arn:{self.partition}:ses:{self.region}:{self.account}:identity/*"
                ],
                conditions={
                    "StringEquals": {"ses:FromAddress": sender, "ses:ApiVersion": "2"}
                },
            )
        )
        self.busy_rules.append(events.Rule(
            self,
            "SendAlertsRegularly",
            description="Travel Scout - instant alerts and weekly summaries",
            schedule=events.Schedule.rate(
                Duration.minutes(settings.send_alerts_every_minutes)
            ),
            targets=[targets.LambdaFunction(function, retry_attempts=0)],
        ))
        return function

    def _let_switch_busy_rules(self) -> None:
        """The chat turns the busy rules on when a Brief is approved; the
        search picks job turns them on or off each day. Only on those rules,
        and only the search picks job can turn one off. None of the busy
        rules targets either function, so naming them makes no loop."""
        names = ",".join(rule.rule_name for rule in self.busy_rules)
        arns = [rule.rule_arn for rule in self.busy_rules]
        for function, allowed in (
            (self.chat, ["events:EnableRule"]),
            (self.pick_searches, ["events:EnableRule", "events:DisableRule"]),
        ):
            function.add_environment(BUSY_RULES_VARIABLE, names)
            function.add_to_role_policy(iam.PolicyStatement(actions=allowed, resources=arns))
        # The admin command line reads them here (docs/deploy.md).
        CfnOutput(self, "BusyRules", value=names)

    def _grant_table(self, function: lambda_.Function) -> None:
        """Only the calls the DynamoDB adapter makes."""
        function.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:DeleteItem",
                    "dynamodb:Query",
                ],
                resources=[self.table.table_arn],
            )
        )

    def _add_model_profile(self, model_id: str) -> bedrock.CfnApplicationInferenceProfile:
        """An application inference profile for the configured model: Bedrock
        bills calls made through it with its tags, which a system-defined
        profile (the `us.` IDs) can't carry, so the model's cost shows as
        Scout's. It routes to the same Regions as
        the profile it copies, or to this Region for a bare model ID. Its
        name includes the model, so changing the model makes a new profile
        without a name clash."""
        geography, _, base_model = model_id.partition(".")
        if geography in PROFILE_GEOGRAPHIES:
            source = (
                f"arn:{self.partition}:bedrock:{self.region}:{self.account}:"
                f"inference-profile/{model_id}"
            )
            # Calls through it are routed by the system profile it copies.
            self._model_routes = [source]
            self._base_model = base_model
        else:
            source = f"arn:{self.partition}:bedrock:{self.region}::foundation-model/{model_id}"
            self._model_routes = []
            self._base_model = model_id
        return bedrock.CfnApplicationInferenceProfile(
            self,
            "ModelProfile",
            inference_profile_name="travel-scout-" + model_id.replace(".", "-").replace(":", "-"),
            # Letters, digits and single separators only (the resource's pattern).
            description="Travel Scout model calls tagged as Scout costs",
            model_source=bedrock.CfnApplicationInferenceProfile.InferenceProfileModelSourceProperty(
                copy_from=source
            ),
        )

    def _grant_model(self, function: lambda_.Function) -> None:
        """InvokeModel (which the Converse API uses) on Scout's application
        inference profile, and on the system-defined profile it copies,
        which routes its calls (the Bedrock docs grant both). The foundation
        model may be called in any Region the profile routes to, but only
        through one of those profiles. The jobs call only Scout's profile:
        its ARN is the model ID they're given."""
        through = [self.model_profile.attr_inference_profile_arn, *self._model_routes]
        function.add_to_role_policy(
            iam.PolicyStatement(actions=["bedrock:InvokeModel"], resources=through)
        )
        function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["bedrock:InvokeModel"],
                resources=[f"arn:{self.partition}:bedrock:*::foundation-model/{self._base_model}"],
                conditions={"StringEquals": {"bedrock:InferenceProfileArn": through}},
            )
        )


def _usd(value: str, setting: str) -> str:
    """A dollar amount from the settings, checked at synth time."""
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise ValueError(f"{setting} must be a dollar amount, not {value!r}.") from None
    if not amount.is_finite() or amount < 0:
        raise ValueError(f"{setting} must be a dollar amount, not {value!r}.")
    return value


def _flag(value, default: bool) -> bool:
    """A boolean from CDK context, which arrives as a string from `-c`."""
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "")
    return bool(value)
