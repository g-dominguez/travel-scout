"""The chat API (issue #14): an API Gateway HTTP API and one Lambda.

Scout's screens are a tab in Travel Tabby's web app, and the Planner signs in
through Travel Tabby (ADR 0005). So the chat API trusts Travel Tabby's prod
user pool: its JWT authorizer takes ID tokens from Travel Tabby's web client,
and the Lambda lets in only verified emails on Scout's Planner allow-list.
Scout's own page, bucket, CDN and user pool were removed in issue #80.
"""

import jsii
from aws_cdk import CfnOutput, Duration, Fn, RemovalPolicy
from aws_cdk import aws_apigateway as apigw_v1
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_apigatewayv2_authorizers as authorizers
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm

from travel_scout.chat_api import (
    CLIENT_ID_VARIABLE,
    ISSUER_VARIABLE,
    PLANNER_EMAILS_VARIABLE,
)

ROUTES = (
    ("/briefs", apigw.HttpMethod.GET),
    ("/briefs", apigw.HttpMethod.POST),
    ("/briefs/{briefId}", apigw.HttpMethod.GET),
    ("/briefs/{briefId}/messages", apigw.HttpMethod.POST),
    ("/briefs/{briefId}/approve", apigw.HttpMethod.POST),
    ("/briefs/{briefId}/booked", apigw.HttpMethod.POST),
    ("/briefs/{briefId}/pause", apigw.HttpMethod.POST),
    ("/briefs/{briefId}/resume", apigw.HttpMethod.POST),
    ("/briefs/{briefId}/stop", apigw.HttpMethod.POST),  # Pause's old name (#87)
    ("/briefs/{briefId}/stretch/{number}", apigw.HttpMethod.POST),
    ("/briefs/{briefId}/proposals/{proposalId}/open", apigw.HttpMethod.POST),
)

# Written by Travel Tabby's prod stage (its ADR 0011). Never the demo's.
TABBY_POOL_PARAMETER = "/travel-tabby/prod/user-pool-id"
TABBY_CLIENT_PARAMETER = "/travel-tabby/prod/web-client-id"
TABBY_ORIGIN = "https://travel-tabby.com"
# Scout's own allow-list, comma-separated emails, made by hand (docs/deploy.md).
# Separate from Travel Tabby's Conductor allow-list.
PLANNER_EMAILS_PARAMETER = "/travel-scout/planner-emails"


@jsii.implements(apigw.IAccessLogSettings)
class _AccessLogs:
    """Access log settings for an HTTP API stage (an interface in CDK)."""

    def __init__(self, destination, format) -> None:
        self._destination = destination
        self._format = format

    @property
    def destination(self):
        return self._destination

    @property
    def format(self):
        return self._format


def add_chat(
    stack, *, code, environment: dict, seats_aero_key, firecrawl_key
) -> lambda_.Function:
    """The chat API, added to the stack.
    `seats_aero_key` is the seats.aero secret: opening a Proposal rechecks
    its seats. `firecrawl_key` is the Firecrawl secret: a city named in a
    Cash Brief is looked up on Google Flights. Returns the chat Lambda, which the spend cap meters: it stops
    calling the model at the cap."""
    # Read when the stack deploys, so a missing parameter fails the deploy.
    tabby_pool_id = ssm.StringParameter.value_for_string_parameter(stack, TABBY_POOL_PARAMETER)
    tabby_client_id = ssm.StringParameter.value_for_string_parameter(
        stack, TABBY_CLIENT_PARAMETER
    )
    # A pool ID starts with its Region, e.g. "us-east-1_AbC".
    tabby_issuer = Fn.join(
        "",
        [
            "https://cognito-idp.",
            Fn.select(0, Fn.split("_", tabby_pool_id)),
            ".amazonaws.com/",
            tabby_pool_id,
        ],
    )
    planner_emails = ssm.StringParameter.from_string_parameter_attributes(
        stack,
        "PlannerEmails",
        parameter_name=PLANNER_EMAILS_PARAMETER,
        force_dynamic_reference=True,
    ).string_value

    log_group = logs.LogGroup(
        stack,
        "ChatLogs",
        retention=logs.RetentionDays.ONE_MONTH,
        removal_policy=RemovalPolicy.DESTROY,
    )
    function = lambda_.Function(
        stack,
        "Chat",
        description="Travel Scout - chat API for Briefs, Proposals and Stretch questions",
        runtime=lambda_.Runtime.PYTHON_3_13,
        architecture=lambda_.Architecture.ARM_64,
        code=code,
        handler="travel_scout.chat_api.handler",
        memory_size=512,
        # API Gateway gives up on an integration after 30 seconds.
        timeout=Duration.seconds(29),
        environment={
            **environment,
            ISSUER_VARIABLE: tabby_issuer,
            CLIENT_ID_VARIABLE: tabby_client_id,
            PLANNER_EMAILS_VARIABLE: planner_emails,
        },
        log_group=log_group,
    )
    stack._grant_table(function)
    stack._grant_model(function)
    seats_aero_key.grant_read(function)
    firecrawl_key.grant_read(function)

    api_logs = logs.LogGroup(
        stack,
        "ChatApiLogs",
        retention=logs.RetentionDays.ONE_MONTH,
        removal_policy=RemovalPolicy.DESTROY,
    )
    api = apigw.HttpApi(
        stack,
        "ChatApi",
        api_name="travel-scout-chat",
        description="Travel Scout - chat API, allow-listed Planner signed in through Travel Tabby",
        create_default_stage=False,
        cors_preflight=apigw.CorsPreflightOptions(
            allow_origins=[TABBY_ORIGIN],
            allow_methods=[apigw.CorsHttpMethod.GET, apigw.CorsHttpMethod.POST],
            allow_headers=["authorization", "content-type"],
            max_age=Duration.hours(1),
        ),
    )
    apigw.HttpStage(
        stack,
        "ChatApiStage",
        http_api=api,
        stage_name="$default",
        auto_deploy=True,
        # One Planner: a low cap keeps a runaway page from spending on Bedrock.
        throttle=apigw.ThrottleSettings(rate_limit=5, burst_limit=10),
        access_log_settings=_AccessLogs(
            destination=apigw.LogGroupLogDestination(api_logs),
            format=apigw_v1.AccessLogFormat.custom(
                '{"requestId":"$context.requestId","route":"$context.routeKey",'
                '"status":"$context.status","latency":"$context.responseLatency",'
                '"authError":"$context.authorizer.error"}'
            ),
        ),
    )
    authorizer = authorizers.HttpJwtAuthorizer(
        "Planner", tabby_issuer, jwt_audience=[tabby_client_id]
    )
    integration = integrations.HttpLambdaIntegration("ChatIntegration", function)
    for path, method in ROUTES:
        api.add_routes(
            path=path,
            methods=[method],
            integration=integration,
            authorizer=authorizer,
        )

    CfnOutput(stack, "ChatApiUrl", value=api.api_endpoint)
    CfnOutput(stack, "ChatFunction", value=function.function_name)
    CfnOutput(stack, "ChatFunctionLogs", value=log_group.log_group_name)
    return function
