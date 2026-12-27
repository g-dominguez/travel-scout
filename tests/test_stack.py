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
        assert table_actions == {
            "dynamodb:GetItem",
            "dynamodb:PutItem",
            "dynamodb:DeleteItem",
            "dynamodb:Query",
        }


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
        if "TRAVEL_SCOUT_SENDER_EMAIL" in f["Properties"]["Environment"]["Variables"]
    ]
    assert with_sender == ["travel_scout.handlers.send_alerts"]


def test_email_settings_use_hyphens_not_em_dashes(emailing):
    assert "\u2014" not in json.dumps(emailing.to_json())
