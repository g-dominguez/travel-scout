"""The mailer port's real adapter: Amazon SES (API v2), plain text only.

The From address is the adapter's, set by the stack (TRAVEL_SCOUT_SENDER_EMAIL)
and verified in SES. While the account is in the SES sandbox, the recipient
must be verified too; see docs/deploy.md.

A failed send raises MailerError, so the Engine doesn't save alert history
for an email that never went out. Errors name the SES error code, never the
email's body.
"""

from travel_scout.ports import Email

CHARSET = "UTF-8"


class MailerError(RuntimeError):
    """SES didn't accept the email."""


class SesMailer:
    def __init__(self, *, sender: str, client=None):
        self._sender = sender
        self._client = client

    def send(self, email: Email) -> None:
        if not self._sender:
            raise MailerError("No sender email is configured (TRAVEL_SCOUT_SENDER_EMAIL).")
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            self._ses().send_email(
                FromEmailAddress=self._sender,
                Destination={"ToAddresses": [email.to]},
                Content={
                    "Simple": {
                        "Subject": {"Data": email.subject, "Charset": CHARSET},
                        "Body": {"Text": {"Data": email.body, "Charset": CHARSET}},
                    }
                },
            )
        except ClientError as e:
            error = e.response.get("Error", {})
            code = error.get("Code", "unknown error")
            raise MailerError(
                f"SES didn't send {email.subject!r} ({code}: {error.get('Message', '')})"
            ) from None
        except BotoCoreError as e:
            raise MailerError(
                f"SES didn't send {email.subject!r} ({type(e).__name__})"
            ) from None

    def __repr__(self) -> str:
        return f"SesMailer(sender={self._sender!r})"

    def _ses(self):
        if self._client is None:
            import boto3

            self._client = boto3.client("sesv2")
        return self._client
