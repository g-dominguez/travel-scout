"""The CDK stack, checked on its synthesized template. No AWS calls."""

import json

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Annotations, Match, Template

import chat
from stack import Settings, TravelScoutStack

ACCOUNT, REGION = "111111111111", "us-east-1"
# The partition is a token in the template, so match from ":bedrock" on.
PROFILE = f":bedrock:{REGION}:{ACCOUNT}:inference-profile/us.anthropic.claude-sonnet-4-6"
# Scout's own application inference profile, which the jobs call (issue #73).
OWN_PROFILE = {"Fn::GetAtt": [Match.string_like_regexp("^ModelProfile"), "InferenceProfileArn"]}
COST_TAG = {"Key": "Project", "Value": "travel-scout"}


@pytest.fixture(scope="module", autouse=True)
def built_page(tmp_path_factory):
    """A stand-in for the built chat page, so no test here needs `npm run build`."""
    web_dist = tmp_path_factory.mktemp("web-dist")
    (web_dist / "index.html").write_text("<!doctype html><title>test</title>")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(chat, "WEB_DIST", web_dist)
        yield web_dist


@pytest.fixture(scope="module")
def template() -> Template:
    app = cdk.App()
    stack = TravelScoutStack(
        app,
        "TravelScout",
        settings=Settings(),
        env=cdk.Environment(account=ACCOUNT, region=REGION),
    )
    return Template.from_stack(stack)


def role_statements(template: Template, function_id: str) -> list[dict]:
    """Every policy statement on the role of the Lambda whose logical ID
    starts with `function_id`."""
    functions = template.find_resources("AWS::Lambda::Function")
    [function] = [f for name, f in functions.items() if name.startswith(function_id)]
    role = function["Properties"]["Role"]["Fn::GetAtt"][0]
    statements = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        if {"Ref": role} in policy["Properties"]["Roles"]:
            statements += policy["Properties"]["PolicyDocument"]["Statement"]
    return statements


def actions(statements: list[dict]) -> set[str]:
    found = set()
    for s in statements:
        found |= {s["Action"]} if isinstance(s["Action"], str) else set(s["Action"])
    return found


def test_one_on_demand_table_with_the_adapters_keys_kept_on_stack_delete(template):
    template.resource_count_is("AWS::DynamoDB::Table", 1)
    template.has_resource(
        "AWS::DynamoDB::Table",
        {
            "Properties": {
                "KeySchema": [
                    {"AttributeName": "pk", "KeyType": "HASH"},
                    {"AttributeName": "sk", "KeyType": "RANGE"},
                ],
                "BillingMode": "PAY_PER_REQUEST",
                "TimeToLiveSpecification": {"AttributeName": "expires_at", "Enabled": True},
                "PointInTimeRecoverySpecification": {"PointInTimeRecoveryEnabled": True},
            },
            "DeletionPolicy": "Retain",
        },
    )


@pytest.mark.parametrize(
    "handler",
    [
        "travel_scout.handlers.pick_searches",
        "travel_scout.handlers.run_searches",
        "travel_scout.handlers.build_proposals",
    ],
)
def test_each_job_runs_one_at_a_time_with_secret_names_not_values(template, handler):
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "Handler": handler,
            "Runtime": "python3.13",
            "ReservedConcurrentExecutions": 1,
            "Environment": {
                "Variables": Match.object_like(
                    {
                        "SEATS_AERO_SECRET_NAME": "travel-scout/seats-aero-api-key",
                        "FIRECRAWL_SECRET_NAME": "travel-scout/firecrawl-api-key",
                        "TRAVEL_SCOUT_MODEL_ID": OWN_PROFILE,
                        "TRAVEL_SCOUT_TABLE": Match.any_value(),
                    }
                )
            },
        },
    )


def test_no_secret_value_or_key_variable_is_in_the_template(template):
    text = json.dumps(template.to_json())

    assert "SEATS_AERO_API_KEY" not in text
    assert "FIRECRAWL_API_KEY" not in text
    assert "resolve:secretsmanager" not in text


def test_the_jobs_run_on_their_schedules(template):
    template.has_resource_properties(
        "AWS::Events::Rule", {"ScheduleExpression": "cron(5 0 * * ? *)"}
    )
    template.has_resource_properties(
        "AWS::Events::Rule", {"ScheduleExpression": "rate(2 minutes)"}
    )
    template.has_resource_properties(
        "AWS::Events::Rule", {"ScheduleExpression": "rate(1 hour)"}
    )


def test_every_job_reaches_the_table_only_through_the_adapters_calls(template):
    for job in ("PickSearches", "RunSearches", "BuildProposals"):
        table_actions = {
            a for a in actions(role_statements(template, job)) if a.startswith("dynamodb:")
        }
        adapter_calls = {
            "dynamodb:GetItem",
            "dynamodb:PutItem",
            "dynamodb:DeleteItem",
            "dynamodb:Query",
        }
        # Building Proposals and running cash searches spend Firecrawl
        # credits, added with UpdateItem.
        spends = ("RunSearches", "BuildProposals")
        extra = {"dynamodb:UpdateItem"} if job in spends else set()
        assert table_actions == adapter_calls | extra


def test_each_job_reads_only_the_secrets_it_needs(template):
    def secrets_read(job: str) -> set[str]:
        names = set()
        for s in role_statements(template, job):
            if "secretsmanager:GetSecretValue" in actions([s]):
                names.add(json.dumps(s["Resource"]))
        return names

    assert secrets_read("PickSearches") == set()
    for job in ("RunSearches", "BuildProposals"):
        both = secrets_read(job)
        assert len(both) == 2
        assert any("travel-scout/seats-aero-api-key-??????" in s for s in both)
        assert any("travel-scout/firecrawl-api-key-??????" in s for s in both)
    both = secrets_read("BuildProposals")
    assert len(both) == 2
    assert any("travel-scout/firecrawl-api-key-??????" in s for s in both)


def test_only_the_model_jobs_can_invoke_the_configured_model(template):
    assert not any(a.startswith("bedrock:") for a in actions(role_statements(template, "RunSearches")))
    for job in ("PickSearches", "BuildProposals"):
        bedrock = [
            s for s in role_statements(template, job) if "bedrock:InvokeModel" in actions([s])
        ]
        assert actions(bedrock) == {"bedrock:InvokeModel"}
        resources = [json.dumps(s["Resource"]) for s in bedrock]
        assert any(PROFILE in r for r in resources)
        [through_profile] = [s for s in bedrock if "foundation-model" in json.dumps(s["Resource"])]
        assert "foundation-model/anthropic.claude-sonnet-4-6" in json.dumps(
            through_profile["Resource"]
        )
        assert json.dumps(through_profile["Condition"]).count(PROFILE) == 1
        assert '"ModelProfile' in json.dumps(through_profile["Condition"])
        assert any('"ModelProfile' in r for r in resources)


def test_the_model_is_called_through_scouts_own_tagged_inference_profile(template):
    [profile] = template.find_resources("AWS::Bedrock::ApplicationInferenceProfile").values()
    props = profile["Properties"]
    assert props["InferenceProfileName"] == "travel-scout-us-anthropic-claude-sonnet-4-6"
    assert PROFILE in json.dumps(props["ModelSource"]["CopyFrom"])
    assert COST_TAG in props["Tags"]


def test_a_bare_model_id_gets_a_one_region_profile_and_no_system_profile_grant():
    template = stack_with(model_id="anthropic.claude-sonnet-4-6")
    [profile] = template.find_resources("AWS::Bedrock::ApplicationInferenceProfile").values()
    source = json.dumps(profile["Properties"]["ModelSource"]["CopyFrom"])
    assert f":bedrock:{REGION}::foundation-model/anthropic.claude-sonnet-4-6" in source
    statements = json.dumps(role_statements(template, "PickSearches"))
    assert "inference-profile/" not in statements
    assert "foundation-model/anthropic.claude-sonnet-4-6" in statements


def test_every_resource_that_takes_tags_carries_the_cost_tag(template):
    """CDK's own custom resource handlers (Custom...) can't be tagged; they
    run only during a deploy, for a fraction of a cent."""
    for kind in (
        "AWS::DynamoDB::Table",
        "AWS::Lambda::Function",
        "AWS::Logs::LogGroup",
        "AWS::Bedrock::ApplicationInferenceProfile",
        "AWS::S3::Bucket",
    ):
        for name, resource in template.find_resources(kind).items():
            if name.startswith("Custom"):
                continue
            assert COST_TAG in resource["Properties"].get("Tags", []), name


def test_names_and_descriptions_use_hyphens_not_em_dashes(template):
    assert "\u2014" not in json.dumps(template.to_json())


# --- The chat (issue #14) ---------------------------------------------------


def only(template: Template, kind: str) -> dict:
    [found] = template.find_resources(kind).values()
    return found["Properties"]


def test_the_login_is_for_one_planner_made_by_hand_with_no_self_sign_up(template):
    pool = only(template, "AWS::Cognito::UserPool")
    assert pool["AdminCreateUserConfig"]["AllowAdminCreateUserOnly"] is True
    assert pool["Policies"]["PasswordPolicy"]["MinimumLength"] >= 12


def test_the_page_signs_in_with_the_code_grant_and_pkce_on_a_public_client(template):
    client = only(template, "AWS::Cognito::UserPoolClient")
    assert client.get("GenerateSecret", False) is False
    assert client["AllowedOAuthFlows"] == ["code"]
    assert client["AllowedOAuthFlowsUserPoolClient"] is True
    assert set(client["AllowedOAuthScopes"]) == {"openid", "email"}
    [callback] = client["CallbackURLs"]
    assert "DomainName" in json.dumps(callback)  # the CloudFront page, not localhost
    assert client["EnableTokenRevocation"] is True


def ssm_parameter_ref(template: Template, name: str) -> dict:
    """A Ref to the template parameter CloudFormation fills from the SSM
    parameter `name` at deploy time."""
    [logical_id] = [
        key
        for key, p in template.to_json()["Parameters"].items()
        if p.get("Type") == "AWS::SSM::Parameter::Value<String>" and p.get("Default") == name
    ]
    return {"Ref": logical_id}


def test_every_chat_route_needs_a_travel_tabby_prod_sign_in(template):
    """ADR 0005: the chat API trusts Travel Tabby's prod pool and web client,
    read from the SSM parameters Travel Tabby's prod stage writes. Its web app
    sends ID tokens, so no scope is required."""
    authorizer = only(template, "AWS::ApiGatewayV2::Authorizer")
    assert authorizer["AuthorizerType"] == "JWT"
    assert authorizer["IdentitySource"] == ["$request.header.Authorization"]
    jwt = authorizer["JwtConfiguration"]
    pool = ssm_parameter_ref(template, "/travel-tabby/prod/user-pool-id")
    client = ssm_parameter_ref(template, "/travel-tabby/prod/web-client-id")
    assert jwt["Audience"] == [client]
    issuer = json.dumps(jwt["Issuer"])
    assert "https://cognito-idp." in issuer
    assert json.dumps(pool) in issuer
    assert "demo" not in json.dumps(template.to_json()["Parameters"])
    routes = template.find_resources("AWS::ApiGatewayV2::Route")
    assert sorted(r["Properties"]["RouteKey"] for r in routes.values()) == [
        "GET /briefs",
        "GET /briefs/{briefId}",
        "POST /briefs",
        "POST /briefs/{briefId}/approve",
        "POST /briefs/{briefId}/booked",
        "POST /briefs/{briefId}/messages",
        "POST /briefs/{briefId}/proposals/{proposalId}/open",
        "POST /briefs/{briefId}/stop",
        "POST /briefs/{briefId}/stretch/{number}",
    ]
    for route in routes.values():
        assert route["Properties"]["AuthorizationType"] == "JWT"
        assert "AuthorizationScopes" not in route["Properties"]


def test_the_chat_lambda_checks_the_same_pool_and_scouts_own_allow_list(template):
    functions = template.find_resources("AWS::Lambda::Function")
    [chat_fn] = [
        f for f in functions.values()
        if f["Properties"].get("Handler") == "travel_scout.chat_api.handler"
    ]
    variables = chat_fn["Properties"]["Environment"]["Variables"]
    authorizer = only(template, "AWS::ApiGatewayV2::Authorizer")["JwtConfiguration"]
    assert variables["TRAVEL_SCOUT_TOKEN_ISSUER"] == authorizer["Issuer"]
    assert [variables["TRAVEL_SCOUT_TOKEN_CLIENT_ID"]] == authorizer["Audience"]
    # Scout's own list, kept outside the repo, read when the stack deploys.
    assert variables["TRAVEL_SCOUT_PLANNER_EMAILS"] == (
        "{{resolve:ssm:/travel-scout/planner-emails}}"
    )
    assert "conductor" not in json.dumps(variables).lower()


def test_the_chat_api_is_throttled_and_logged_and_answers_travel_tabby(template):
    stage = only(template, "AWS::ApiGatewayV2::Stage")
    assert stage["StageName"] == "$default"
    assert stage["DefaultRouteSettings"]["ThrottlingRateLimit"] == 5
    assert "requestId" in stage["AccessLogSettings"]["Format"]
    assert "authorization" not in stage["AccessLogSettings"]["Format"].lower()
    cors = only(template, "AWS::ApiGatewayV2::Api")["CorsConfiguration"]
    assert cors["AllowOrigins"] == ["https://travel-tabby.com"]
    assert set(cors["AllowHeaders"]) == {"authorization", "content-type"}


def test_the_chat_lambda_reads_the_table_the_model_and_the_two_secrets_it_needs(template):
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {"Handler": "travel_scout.chat_api.handler", "Timeout": 29},
    )
    statements = role_statements(template, "Chat")
    table = {a for a in actions(statements) if a.startswith("dynamodb:")}
    jobs = {
        a for a in actions(role_statements(template, "RunSearches")) if a.startswith("dynamodb:")
    }
    # The same calls the DynamoDB adapter makes, plus keeping the Firecrawl
    # credits a city lookup spends, as the search job keeps a cash search's.
    assert table == jobs
    assert "bedrock:InvokeModel" in actions(statements)
    # Opening a Proposal rechecks its seats on seats.aero; a city in a Cash
    # Brief is looked up on Google Flights through Firecrawl.
    secrets = sorted(
        json.dumps(s["Resource"])
        for s in statements
        if "secretsmanager:GetSecretValue" in actions([s])
    )
    assert len(secrets) == 2
    assert "travel-scout/firecrawl-api-key-??????" in secrets[0]
    assert "travel-scout/seats-aero-api-key-??????" in secrets[1]


def test_the_page_is_served_from_a_private_bucket_through_cloudfront(template):
    bucket = only(template, "AWS::S3::Bucket")
    assert bucket["PublicAccessBlockConfiguration"] == {
        "BlockPublicAcls": True,
        "BlockPublicPolicy": True,
        "IgnorePublicAcls": True,
        "RestrictPublicBuckets": True,
    }
    template.resource_count_is("AWS::CloudFront::OriginAccessControl", 1)
    config = only(template, "AWS::CloudFront::Distribution")["DistributionConfig"]
    assert config["DefaultCacheBehavior"]["ViewerProtocolPolicy"] == "redirect-to-https"
    assert {e["ErrorCode"] for e in config["CustomErrorResponses"]} == {403, 404}
    headers = only(template, "AWS::CloudFront::ResponseHeadersPolicy")
    security = headers["ResponseHeadersPolicyConfig"]["SecurityHeadersConfig"]
    assert "frame-ancestors 'none'" in json.dumps(security["ContentSecurityPolicy"])


def test_alert_links_point_at_the_chat_page_unless_an_app_url_is_set(template):
    functions = template.find_resources("AWS::Lambda::Function")
    [jobs] = [
        f for f in functions.values()
        if f["Properties"].get("Handler") == "travel_scout.handlers.run_searches"
    ]
    app_url = jobs["Properties"]["Environment"]["Variables"]["TRAVEL_SCOUT_APP_URL"]
    assert "DomainName" in json.dumps(app_url)


def test_synth_refuses_when_the_chat_page_isnt_built(tmp_path):
    with pytest.raises(FileNotFoundError, match="npm --prefix web run build"):
        TravelScoutStack(
            cdk.App(),
            "TravelScout",
            settings=Settings(web_dist=str(tmp_path)),
            env=cdk.Environment(account=ACCOUNT, region=REGION),
        )
# --- Email (issue #13) ------------------------------------------------------

PLANNER = "planner@example.com"
SENDER = "scout@example.com"


def stack_template(settings: Settings) -> Template:
    stack = TravelScoutStack(
        cdk.App(),
        "TravelScout",
        settings=settings,
        env=cdk.Environment(account=ACCOUNT, region=REGION),
    )
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def emailing() -> Template:
    return stack_template(
        Settings(planner_email=PLANNER, sender_email=SENDER, app_url="https://scout.example.com")
    )


def ses_statements(template: Template, job: str) -> list[dict]:
    return [
        s
        for s in role_statements(template, job)
        if any(a.startswith("ses:") for a in actions([s]))
    ]


def test_with_no_planner_email_the_stack_has_no_email_job_or_identity(template):
    template.resource_count_is("AWS::SES::EmailIdentity", 0)
    functions = template.find_resources(
        "AWS::Lambda::Function",
        {"Properties": {"Handler": "travel_scout.handlers.send_alerts"}},
    )
    assert functions == {}


def test_the_alerts_job_mails_the_planner_from_the_sender_with_thread_links(emailing):
    emailing.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "Handler": "travel_scout.handlers.send_alerts",
            "Runtime": "python3.13",
            "ReservedConcurrentExecutions": 1,
            "Environment": {
                "Variables": Match.object_like(
                    {
                        "TRAVEL_SCOUT_PLANNER_EMAIL": PLANNER,
                        "TRAVEL_SCOUT_SENDER_EMAIL": SENDER,
                        "TRAVEL_SCOUT_APP_URL": "https://scout.example.com",
                        "TRAVEL_SCOUT_TABLE": Match.any_value(),
                    }
                )
            },
        },
    )


def test_the_alerts_job_runs_every_ten_minutes(emailing):
    emailing.has_resource_properties(
        "AWS::Events::Rule", {"ScheduleExpression": "rate(10 minutes)"}
    )


def test_the_sender_is_an_ses_email_identity_in_the_stack(emailing):
    emailing.resource_count_is("AWS::SES::EmailIdentity", 1)
    emailing.has_resource_properties("AWS::SES::EmailIdentity", {"EmailIdentity": SENDER})


def test_the_sender_defaults_to_the_planner(template):
    t = stack_template(Settings(planner_email=PLANNER))
    t.has_resource_properties("AWS::SES::EmailIdentity", {"EmailIdentity": PLANNER})


def test_an_identity_verified_outside_the_stack_is_left_alone():
    t = stack_template(Settings(planner_email=PLANNER, manage_sender_identity=False))
    t.resource_count_is("AWS::SES::EmailIdentity", 0)
    assert ses_statements(t, "SendAlerts")


def test_only_the_alerts_job_can_send_and_only_from_the_sender(emailing):
    for job in ("PickSearches", "RunSearches", "BuildProposals"):
        assert ses_statements(emailing, job) == []
    [statement] = ses_statements(emailing, "SendAlerts")
    assert actions([statement]) == {"ses:SendEmail"}
    assert ":ses:us-east-1:111111111111:identity/*" in json.dumps(statement["Resource"])
    assert statement["Condition"] == {
        "StringEquals": {"ses:FromAddress": SENDER, "ses:ApiVersion": "2"}
    }


def test_the_alerts_job_reads_no_secret_and_calls_no_model(emailing):
    statements = role_statements(emailing, "SendAlerts")
    assert not any(a.startswith(("secretsmanager:", "bedrock:")) for a in actions(statements))
    table_actions = {a for a in actions(statements) if a.startswith("dynamodb:")}
    assert table_actions == {
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:DeleteItem",
        "dynamodb:Query",
    }


def test_only_the_alerts_job_knows_the_sender(emailing):
    functions = emailing.find_resources("AWS::Lambda::Function")
    with_sender = [
        f["Properties"]["Handler"]
        for f in functions.values()
        if "TRAVEL_SCOUT_SENDER_EMAIL"
        in f["Properties"].get("Environment", {}).get("Variables", {})
    ]
    assert with_sender == ["travel_scout.handlers.send_alerts"]


def test_email_settings_use_hyphens_not_em_dashes(emailing):
    assert "\u2014" not in json.dumps(emailing.to_json())


# --- Spend cap (issue #12) -----------------------------------------------------


def stack_with(**settings) -> Template:
    app = cdk.App()
    stack = TravelScoutStack(
        app,
        "TravelScout",
        settings=Settings(**settings),
        env=cdk.Environment(account=ACCOUNT, region=REGION),
    )
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def with_email() -> Template:
    return stack_with(planner_email="planner@example.com")


def test_a_monthly_25_dollar_cost_budget_emails_the_planner_at_80_percent(with_email):
    with_email.resource_count_is("AWS::Budgets::Budget", 1)
    # The cap counts the whole account, not only Scout's tagged costs (#73).
    [budget] = with_email.find_resources("AWS::Budgets::Budget").values()
    assert "CostFilters" not in budget["Properties"]["Budget"]
    assert "FilterExpression" not in budget["Properties"]["Budget"]
    with_email.has_resource_properties(
        "AWS::Budgets::Budget",
        {
            "Budget": {
                "BudgetName": "travel-scout-monthly-cap",
                "BudgetType": "COST",
                "TimeUnit": "MONTHLY",
                "BudgetLimit": {"Amount": 25, "Unit": "USD"},
                "CostTypes": {"IncludeCredit": False, "IncludeRefund": False},
            },
            "NotificationsWithSubscribers": [
                {
                    "Notification": {
                        "NotificationType": "ACTUAL",
                        "ComparisonOperator": "GREATER_THAN",
                        "Threshold": 80,
                        "ThresholdType": "PERCENTAGE",
                    },
                    "Subscribers": [
                        {"SubscriptionType": "EMAIL", "Address": "planner@example.com"}
                    ],
                }
            ],
        },
    )


def test_without_a_planner_email_the_budget_has_no_alarm_and_synth_warns():
    app = cdk.App()
    stack = TravelScoutStack(
        app, "TravelScout", settings=Settings(),
        env=cdk.Environment(account=ACCOUNT, region=REGION),
    )
    template = Template.from_stack(stack)

    [budget] = template.find_resources("AWS::Budgets::Budget").values()
    assert "NotificationsWithSubscribers" not in budget["Properties"]
    warnings = Annotations.from_stack(stack).find_warning("*", Match.string_like_regexp("plannerEmail"))
    assert warnings


def test_the_cap_and_firecrawl_price_are_settings(with_email):
    template = stack_with(monthly_spend_cap_usd="40", firecrawl_usd_per_credit="0.0008")

    template.has_resource_properties(
        "AWS::Budgets::Budget",
        {"Budget": Match.object_like({"BudgetLimit": {"Amount": 40, "Unit": "USD"}})},
    )
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "Handler": "travel_scout.handlers.build_proposals",
            "Environment": {
                "Variables": Match.object_like(
                    {
                        "TRAVEL_SCOUT_SPEND_CAP_USD": "40",
                        "TRAVEL_SCOUT_FIRECRAWL_USD_PER_CREDIT": "0.0008",
                        "TRAVEL_SCOUT_BUDGET_NAME": "travel-scout-monthly-cap",
                        "TRAVEL_SCOUT_BUDGET_ACCOUNT": ACCOUNT,
                    }
                )
            },
        },
    )


def test_a_cap_that_is_not_a_dollar_amount_fails_synth():
    with pytest.raises(ValueError, match="monthlySpendCapUsd"):
        stack_with(monthly_spend_cap_usd="lots")


def test_the_chat_reads_the_spend_so_it_can_stop_calling_the_model_at_the_cap(with_email):
    with_email.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "Handler": "travel_scout.chat_api.handler",
            "Environment": {
                "Variables": Match.object_like(
                    {
                        "TRAVEL_SCOUT_SPEND_CAP_USD": "25",
                        "TRAVEL_SCOUT_BUDGET_NAME": "travel-scout-monthly-cap",
                        "TRAVEL_SCOUT_BUDGET_ACCOUNT": ACCOUNT,
                    }
                )
            },
        },
    )
    assert "aws-portal:ViewBilling" in actions(role_statements(with_email, "Chat"))


def test_only_the_jobs_the_switch_stops_can_read_the_budget(with_email):
    def budget_statements(job):
        return [
            s for s in role_statements(with_email, job)
            if "budgets:ViewBudget" in actions([s])
        ]

    assert budget_statements("RunSearches") == []
    for job in ("PickSearches", "BuildProposals", "Chat"):
        [statement] = budget_statements(job)
        assert actions([statement]) == {"budgets:ViewBudget"}
        assert "budget/travel-scout-monthly-cap" in json.dumps(statement["Resource"])
    assert not any(
        a.startswith("budgets:") and a != "budgets:ViewBudget"
        for job in ("PickSearches", "RunSearches", "BuildProposals", "Chat")
        for a in actions(role_statements(with_email, job))
    )


# --- Turning the busy jobs on and off (issue #43) ----------------------------

BUSY_RULES = ("RunSearchesThroughTheDay", "BuildProposalsRegularly", "SendAlertsRegularly")


def rule_ids(template: Template) -> dict[str, str]:
    """Each rule's logical ID by the name the stack gives it."""
    ids = {}
    for logical_id in template.find_resources("AWS::Events::Rule"):
        for name in (*BUSY_RULES, "PickSearchesDaily"):
            if logical_id.startswith(name):
                ids[name] = logical_id
    return ids


def rule_statements(template: Template, function_id: str) -> list[dict]:
    return [
        s
        for s in role_statements(template, function_id)
        if any(a.startswith("events:") for a in actions([s]))
    ]


def test_the_chat_turns_the_busy_rules_on_and_only_pick_searches_turns_them_off(emailing):
    ids = rule_ids(emailing)
    busy_arns = [{"Fn::GetAtt": [ids[name], "Arn"]} for name in BUSY_RULES]
    for function_id, allowed in (
        ("Chat", {"events:EnableRule"}),
        ("PickSearches", {"events:EnableRule", "events:DisableRule"}),
    ):
        [statement] = rule_statements(emailing, function_id)
        assert actions([statement]) == allowed
        assert sorted(statement["Resource"], key=json.dumps) == sorted(busy_arns, key=json.dumps)
        assert ids["PickSearchesDaily"] not in json.dumps(statement)
    for job in ("RunSearches", "BuildProposals", "SendAlerts"):
        assert rule_statements(emailing, job) == []


def test_only_the_chat_and_pick_searches_get_the_busy_rule_names(emailing):
    ids = rule_ids(emailing)
    functions = emailing.find_resources("AWS::Lambda::Function")
    names = {
        f["Properties"]["Handler"]: f["Properties"]["Environment"]["Variables"][
            "TRAVEL_SCOUT_BUSY_RULES"
        ]
        for f in functions.values()
        if "TRAVEL_SCOUT_BUSY_RULES"
        in f["Properties"].get("Environment", {}).get("Variables", {})
    }
    assert set(names) == {
        "travel_scout.chat_api.handler",
        "travel_scout.handlers.pick_searches",
    }
    for value in names.values():
        refs = json.dumps(value)
        assert all(ids[name] in refs for name in BUSY_RULES)
        assert ids["PickSearchesDaily"] not in refs


def test_the_busy_rule_names_are_a_stack_output_for_the_admin_command_line(emailing):
    ids = rule_ids(emailing)
    [output] = [o for name, o in emailing.find_outputs("*").items() if name == "BusyRules"]
    refs = json.dumps(output["Value"])
    assert all(ids[name] in refs for name in BUSY_RULES)
    assert ids["PickSearchesDaily"] not in refs


def test_without_alerts_the_busy_rules_are_the_two_left(template):
    ids = rule_ids(template)
    assert "SendAlertsRegularly" not in ids
    [statement] = rule_statements(template, "PickSearches")
    assert len(statement["Resource"]) == 2
