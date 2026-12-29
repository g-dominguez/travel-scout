"""The SES mailer, checked against a stubbed SES v2 client: the request it
would make, and what happens when SES refuses. Nothing is sent. Addresses are
made up."""

import boto3
import pytest
from botocore.stub import Stubber

from travel_scout.ports import Email
from travel_scout.ses import MailerError, SesMailer

SENDER = "scout@example.com"
PLANNER = "planner@example.com"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_CONFIG_FILE", "/dev/null")
    return boto3.client("sesv2", region_name="us-east-1")


def test_an_email_goes_to_the_planner_as_plain_text_from_the_sender(client):
    email = Email(
        to=PLANNER,
        subject="Travel Scout alert: NCE to LAX",
        body="New: one Proposal\nhttps://scout.example.com/briefs/b1",
    )
    with Stubber(client) as stub:
        stub.add_response(
            "send_email",
            {"MessageId": "made-up-id"},
            {
                "FromEmailAddress": SENDER,
                "Destination": {"ToAddresses": [PLANNER]},
                "Content": {
                    "Simple": {
                        "Subject": {"Data": email.subject, "Charset": "UTF-8"},
                        "Body": {"Text": {"Data": email.body, "Charset": "UTF-8"}},
                    }
                },
            },
        )
        SesMailer(sender=SENDER, client=client).send(email)
        stub.assert_no_pending_responses()


def test_a_refused_send_raises_naming_the_error_but_not_the_body(client):
    email = Email(to=PLANNER, subject="Travel Scout alert", body="secret-ish body text")
    with Stubber(client) as stub:
        stub.add_client_error(
            "send_email",
            service_error_code="MessageRejected",
            service_message="Email address is not verified.",
            http_status_code=400,
        )
        with pytest.raises(MailerError) as raised:
            SesMailer(sender=SENDER, client=client).send(email)

    message = str(raised.value)
    assert "MessageRejected" in message
    assert "not verified" in message
    assert "secret-ish body text" not in message


def test_no_sender_means_no_send():
    with pytest.raises(MailerError, match="sender"):
        SesMailer(sender="").send(Email(to=PLANNER, subject="s", body="b"))
