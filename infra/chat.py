"""The chat (issue #14): the React page on CloudFront, a Cognito login for the
one Planner, and the chat API (API Gateway HTTP API and one Lambda).

Since issue #78 (ADR 0005) the chat API trusts Travel Tabby's prod user pool,
not Scout's own: its JWT authorizer takes ID tokens from Travel Tabby's web
client, and the Lambda lets in only verified emails on Scout's Planner
allow-list. Scout's own pool and page stay until the Travel Tabby tab works,
but they can no longer reach the API.

- `WebApp`: a private S3 bucket behind CloudFront (origin access control).
  The page's URL is the app URL alert emails link to.
- `add_chat`: the Cognito user pool (no self sign-up; the Planner's user is
  made by hand, see docs/deploy.md), its managed login domain and public app
  client (authorization code grant with PKCE, no secret), the HTTP API with a
  JWT authorizer on every route, the chat Lambda, and the page's files plus a
  `config.json` telling the page where the API and the login are.
"""

from pathlib import Path

import jsii
from aws_cdk import CfnOutput, Duration, Fn, RemovalPolicy, Stack
from aws_cdk import aws_apigateway as apigw_v1
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_apigatewayv2_authorizers as authorizers
from aws_cdk import aws_apigatewayv2_integrations as integrations
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_deployment as s3_deployment
from aws_cdk import aws_ssm as ssm
from constructs import Construct

from travel_scout.chat_api import (
    CLIENT_ID_VARIABLE,
    ISSUER_VARIABLE,
    PLANNER_EMAILS_VARIABLE,
)

WEB_DIST = Path(__file__).resolve().parent.parent / "web" / "dist"

ROUTES = (
    ("/briefs", apigw.HttpMethod.GET),
    ("/briefs", apigw.HttpMethod.POST),
    ("/briefs/{briefId}", apigw.HttpMethod.GET),
    ("/briefs/{briefId}/messages", apigw.HttpMethod.POST),
    ("/briefs/{briefId}/approve", apigw.HttpMethod.POST),
    ("/briefs/{briefId}/booked", apigw.HttpMethod.POST),
    ("/briefs/{briefId}/stop", apigw.HttpMethod.POST),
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


class WebApp(Construct):
    """The page's files in a private bucket, served by CloudFront."""

    def __init__(self, scope: Construct, construct_id: str) -> None:
        super().__init__(scope, construct_id)
        stack = Stack.of(self)
        self.bucket = s3.Bucket(
            self,
            "Files",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            # Only the built page lives here; the build makes it again.
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )
        csp = "; ".join(
            [
                "default-src 'self'",
                "script-src 'self'",
                "style-src 'self'",
                "img-src 'self' data:",
                f"connect-src 'self' https://*.execute-api.{stack.region}.amazonaws.com "
                f"https://*.auth.{stack.region}.amazoncognito.com",
                "frame-ancestors 'none'",
                "base-uri 'self'",
                "form-action 'self'",
            ]
        )
        headers = cloudfront.ResponseHeadersPolicy(
            self,
            "SecurityHeaders",
            comment="Travel Scout - security headers for the chat page",
            security_headers_behavior=cloudfront.ResponseSecurityHeadersBehavior(
                content_security_policy=cloudfront.ResponseHeadersContentSecurityPolicy(
                    content_security_policy=csp, override=True
                ),
                strict_transport_security=cloudfront.ResponseHeadersStrictTransportSecurity(
                    access_control_max_age=Duration.days(365),
                    include_subdomains=True,
                    override=True,
                ),
                content_type_options=cloudfront.ResponseHeadersContentTypeOptions(override=True),
                frame_options=cloudfront.ResponseHeadersFrameOptions(
                    frame_option=cloudfront.HeadersFrameOption.DENY, override=True
                ),
                referrer_policy=cloudfront.ResponseHeadersReferrerPolicy(
                    referrer_policy=cloudfront.HeadersReferrerPolicy.SAME_ORIGIN, override=True
                ),
            ),
        )
        # Every page path (e.g. /briefs/{id}) is the one-page app.
        index = [
            cloudfront.ErrorResponse(
                http_status=status,
                response_http_status=200,
                response_page_path="/index.html",
                ttl=Duration.seconds(0),
            )
            for status in (403, 404)
        ]
        self.distribution = cloudfront.Distribution(
            self,
            "Distribution",
            comment="Travel Scout - chat page",
            default_root_object="index.html",
            default_behavior=cloudfront.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(self.bucket),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                cache_policy=cloudfront.CachePolicy.CACHING_OPTIMIZED,
                response_headers_policy=headers,
            ),
            error_responses=index,
            price_class=cloudfront.PriceClass.PRICE_CLASS_100,
        )
        self.url = f"https://{self.distribution.distribution_domain_name}"


def add_chat(
    stack, *, settings, web: WebApp, code, environment: dict, seats_aero_key, firecrawl_key
) -> lambda_.Function:
    """The login, the chat API and the page's files, added to the stack.
    `seats_aero_key` is the seats.aero secret: opening a Proposal rechecks
    its seats. `firecrawl_key` is the Firecrawl secret: a city named in a
    Cash Brief is looked up on Google Flights. Returns the chat Lambda, which the spend cap meters: it stops
    calling the model at the cap."""
    web_dist = Path(settings.web_dist) if settings.web_dist else WEB_DIST
    if not (web_dist / "index.html").exists():
        raise FileNotFoundError(
            f"The chat page isn't built ({web_dist}). Run `npm --prefix web ci` and "
            "`npm --prefix web run build` first."
        )
    page_urls = [f"{web.url}/"] + ([f"{settings.dev_url.rstrip('/')}/"] if settings.dev_url else [])
    api_origins = [TABBY_ORIGIN] + ([settings.dev_url.rstrip("/")] if settings.dev_url else [])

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

    users = cognito.UserPool(
        stack,
        "Planners",
        user_pool_name="travel-scout-planner",
        self_sign_up_enabled=False,
        sign_in_aliases=cognito.SignInAliases(email=True),
        sign_in_case_sensitive=False,
        standard_attributes=cognito.StandardAttributes(
            email=cognito.StandardAttribute(required=True, mutable=True)
        ),
        password_policy=cognito.PasswordPolicy(
            min_length=12,
            require_lowercase=True,
            require_uppercase=True,
            require_digits=True,
            require_symbols=False,
            temp_password_validity=Duration.days(3),
        ),
        mfa=cognito.Mfa.OPTIONAL,
        mfa_second_factor=cognito.MfaSecondFactor(sms=False, otp=True),
        account_recovery=cognito.AccountRecovery.EMAIL_ONLY,
        feature_plan=cognito.FeaturePlan.LITE,
        # The Planner's user outlives the stack.
        removal_policy=RemovalPolicy.RETAIN,
    )
    domain_prefix = settings.login_domain_prefix or f"travel-scout-{stack.account}"
    domain = users.add_domain(
        "Login", cognito_domain=cognito.CognitoDomainOptions(domain_prefix=domain_prefix)
    )
    client = users.add_client(
        "Page",
        user_pool_client_name="travel-scout-page",
        generate_secret=False,
        auth_flows=cognito.AuthFlow(user_srp=True),
        o_auth=cognito.OAuthSettings(
            flows=cognito.OAuthFlows(authorization_code_grant=True),
            scopes=[cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL],
            callback_urls=page_urls,
            logout_urls=page_urls,
        ),
        supported_identity_providers=[cognito.UserPoolClientIdentityProvider.COGNITO],
        prevent_user_existence_errors=True,
        enable_token_revocation=True,
        access_token_validity=Duration.hours(1),
        id_token_validity=Duration.hours(1),
        refresh_token_validity=Duration.days(1),
    )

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
            allow_origins=api_origins,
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

    s3_deployment.BucketDeployment(
        stack,
        "ChatPage",
        destination_bucket=web.bucket,
        sources=[
            s3_deployment.Source.asset(str(web_dist), exclude=["config.json"]),
            s3_deployment.Source.json_data(
                "config.json",
                {
                    "apiUrl": api.api_endpoint,
                    "loginDomain": domain.base_url(),
                    "userPoolClientId": client.user_pool_client_id,
                },
            ),
        ],
        distribution=web.distribution,
        distribution_paths=["/*"],
        prune=True,
    )

    CfnOutput(stack, "AppUrl", value=web.url)
    CfnOutput(stack, "ChatApiUrl", value=api.api_endpoint)
    CfnOutput(stack, "UserPoolId", value=users.user_pool_id)
    CfnOutput(stack, "UserPoolClientId", value=client.user_pool_client_id)
    CfnOutput(stack, "LoginUrl", value=domain.base_url())
    CfnOutput(stack, "ChatFunction", value=function.function_name)
    CfnOutput(stack, "ChatFunctionLogs", value=log_group.log_group_name)
    return function
