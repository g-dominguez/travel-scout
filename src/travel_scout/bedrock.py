"""The Bedrock model adapter: Claude on Amazon Bedrock through the Converse API
(ADR 0003).

The model ID comes from the TRAVEL_SCOUT_MODEL_ID environment variable, or
DEFAULT_MODEL_ID. Newer Claude models on Bedrock are called through an
inference profile ID (the `us.` prefix) rather than the bare model ID. When
hosted, it is the ARN of Scout's own tagged application inference profile,
so the calls' cost shows as Scout's (issue #73). AWS
credentials and the Region come from the usual boto3 sources (the Lambda role
and AWS_REGION when hosted).
"""

import logging
import os
from collections.abc import Callable

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from travel_scout.ports import ModelError

DEFAULT_MODEL_ID = "us.anthropic.claude-sonnet-4-6"
MODEL_ID_VARIABLE = "TRAVEL_SCOUT_MODEL_ID"

logger = logging.getLogger(__name__)

MAX_TOKENS = 16_000
"""Always set: left unset, Bedrock reserves the model's maximum against the
quota. A reply that reaches it is cut off and raises ModelError. The search
picks reply is kept short (search_picks.MAX_PICKS) so it stays well under."""


class BedrockModel:
    """A Model backed by Bedrock's Converse API. Each reply's input and output
    tokens go to `on_usage`, cut-off replies included, so a run can say what
    it used. Only counts: never the prompt or the reply."""

    def __init__(
        self,
        *,
        client=None,
        model_id: str | None = None,
        max_tokens: int = MAX_TOKENS,
        on_usage: Callable[[int, int], None] = lambda input_tokens, output_tokens: None,
    ) -> None:
        self._client = client
        self._model_id = model_id or os.getenv(MODEL_ID_VARIABLE) or DEFAULT_MODEL_ID
        self._max_tokens = max_tokens
        self._on_usage = on_usage

    def respond(self, prompt: str) -> str:
        try:
            response = self._bedrock().converse(
                modelId=self._model_id,
                messages=[{"role": "user", "content": [{"text": prompt}]}],
                inferenceConfig={"maxTokens": self._max_tokens},
            )
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "unknown error")
            raise ModelError(f"Bedrock refused the call ({code}).") from e
        except BotoCoreError as e:
            raise ModelError(f"Couldn't call Bedrock ({type(e).__name__}).") from e
        usage = response.get("usage", {})
        self._on_usage(usage.get("inputTokens", 0), usage.get("outputTokens", 0))
        if response.get("stopReason") == "max_tokens":
            # A cut-off reply would only fail to parse later, under a
            # misleading reason. No content in the log: it may quote the Planner.
            tokens = response.get("usage", {}).get("outputTokens", "?")
            logger.warning(
                "Model reply cut off at the token cap (%s output tokens)", tokens
            )
            raise ModelError("The model's reply was cut off at the token cap.")
        # Reasoning blocks, when the model thinks first, aren't part of the reply.
        blocks = response.get("output", {}).get("message", {}).get("content", [])
        texts = [block["text"] for block in blocks if "text" in block]
        if not texts:
            raise ModelError("Bedrock's reply had no text.")
        return "".join(texts)

    def _bedrock(self):
        if self._client is None:
            import boto3  # only when hosted; tests pass a client

            self._client = boto3.client(
                "bedrock-runtime",
                config=Config(retries={"max_attempts": 5, "mode": "adaptive"}),
            )
        return self._client
