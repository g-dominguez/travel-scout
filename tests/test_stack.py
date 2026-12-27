"""The CDK stack, checked on its synthesized template. No AWS calls."""

import json

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from stack import Settings, TravelScoutStack

ACCOUNT, REGION = "111111111111", "us-east-1"
# The partition is a token in the template, so match from ":bedrock" on.
PROFILE = f":bedrock:{REGION}:{ACCOUNT}:inference-profile/us.anthropic.claude-sonnet-5-5"


@pytest.fixture(scope="module")
def template(tmp_path_factory) -> Template:
    # A stand-in for the built chat page, so the tests don't need a build.
    web_dist = tmp_path_factory.mktemp("web-dist")
    (web_dist / "index.html").write_text("<!doctype html><title>test</title>")
    app = cdk.App()
    stack = TravelScoutStack(
        app,
        "TravelScout",
        settings=Settings(web_dist=str(web_dist)),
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
                        "TRAVEL_SCOUT_MODEL_ID": "us.anthropic.claude-sonnet-5-5",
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
        assert table_actions == {"dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query"}


def test_each_job_reads_only_the_secrets_it_needs(template):
    def secrets_read(job: str) -> set[str]:
        names = set()
        for s in role_statements(template, job):
            if "secretsmanager:GetSecretValue" in actions([s]):
                names.add(json.dumps(s["Resource"]))
        return names

    assert secrets_read("PickSearches") == set()
    [seats] = secrets_read("RunSearches")
    assert "travel-scout/seats-aero-api-key-??????" in seats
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
        assert "foundation-model/anthropic.claude-sonnet-5-5" in json.dumps(
            through_profile["Resource"]
        )
        assert json.dumps(through_profile["Condition"]).count(PROFILE) == 1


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


def test_every_chat_route_needs_a_signed_in_planners_access_token(template):
    authorizer = only(template, "AWS::ApiGatewayV2::Authorizer")
    assert authorizer["AuthorizerType"] == "JWT"
    assert authorizer["IdentitySource"] == ["$request.header.Authorization"]
    assert "cognito-idp" in json.dumps(authorizer["JwtConfiguration"]["Issuer"])
    routes = template.find_resources("AWS::ApiGatewayV2::Route")
    assert sorted(r["Properties"]["RouteKey"] for r in routes.values()) == [
        "GET /briefs",
        "GET /briefs/{briefId}",
        "POST /briefs",
        "POST /briefs/{briefId}/approve",
        "POST /briefs/{briefId}/messages",
    ]
    for route in routes.values():
        assert route["Properties"]["AuthorizationType"] == "JWT"
        assert route["Properties"]["AuthorizationScopes"] == ["openid"]


def test_the_chat_api_is_throttled_and_logged_and_answers_only_the_page(template):
    stage = only(template, "AWS::ApiGatewayV2::Stage")
    assert stage["StageName"] == "$default"
    assert stage["DefaultRouteSettings"]["ThrottlingRateLimit"] == 5
    assert "requestId" in stage["AccessLogSettings"]["Format"]
    cors = only(template, "AWS::ApiGatewayV2::Api")["CorsConfiguration"]
    [origin] = cors["AllowOrigins"]
    assert "DomainName" in json.dumps(origin)


def test_the_chat_lambda_reads_the_table_and_the_model_but_no_secret(template):
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {"Handler": "travel_scout.chat_api.handler", "Timeout": 29},
    )
    statements = role_statements(template, "Chat")
    assert {a for a in actions(statements) if a.startswith("dynamodb:")} == {
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:Query",
    }
    assert "bedrock:InvokeModel" in actions(statements)
    assert "secretsmanager:GetSecretValue" not in actions(statements)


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
