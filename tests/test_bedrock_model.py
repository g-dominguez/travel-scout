"""The Bedrock model adapter, driven with a stand-in for the bedrock-runtime
client. Never calls AWS."""

import pytest
from botocore.exceptions import ClientError

from travel_scout.bedrock import DEFAULT_MODEL_ID, BedrockModel
from travel_scout.ports import ModelError


class StubClient:
    """Answers `converse` with a canned response and keeps each request."""

    def __init__(self, response=None, error: Exception | None = None) -> None:
        self.requests: list[dict] = []
        self._response = response
        self._error = error

    def converse(self, **request):
        self.requests.append(request)
        if self._error:
            raise self._error
        return self._response


def text_response(*blocks: dict) -> dict:
    return {
        "output": {"message": {"role": "assistant", "content": list(blocks)}},
        "stopReason": "end_turn",
        "usage": {"inputTokens": 10, "outputTokens": 5, "totalTokens": 15},
    }


def test_the_prompt_goes_to_converse_and_the_text_comes_back():
    client = StubClient(text_response({"text": '{"searches": []}'}))
    model = BedrockModel(client=client, model_id="us.anthropic.example")

    assert model.respond("Pick searches") == '{"searches": []}'
    [request] = client.requests
    assert request["modelId"] == "us.anthropic.example"
    assert request["messages"] == [
        {"role": "user", "content": [{"text": "Pick searches"}]}
    ]
    assert request["inferenceConfig"]["maxTokens"] > 0  # always set explicitly


def test_reasoning_blocks_are_left_out_of_the_reply():
    client = StubClient(
        text_response(
            {"reasoningContent": {"reasoningText": {"text": "thinking..."}}},
            {"text": "part one, "},
            {"text": "part two"},
        )
    )

    assert BedrockModel(client=client).respond("hi") == "part one, part two"


def test_the_model_id_comes_from_the_environment_or_the_default(monkeypatch):
    client = StubClient(text_response({"text": "ok"}))

    monkeypatch.delenv("TRAVEL_SCOUT_MODEL_ID", raising=False)
    BedrockModel(client=client).respond("hi")
    monkeypatch.setenv("TRAVEL_SCOUT_MODEL_ID", "eu.anthropic.other")
    BedrockModel(client=client).respond("hi")

    assert [r["modelId"] for r in client.requests] == [
        DEFAULT_MODEL_ID,
        "eu.anthropic.other",
    ]


def test_a_refused_call_raises_model_error():
    error = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": "made up"}},
        "Converse",
    )
    model = BedrockModel(client=StubClient(error=error))

    with pytest.raises(ModelError, match="AccessDeniedException"):
        model.respond("hi")


def test_a_reply_with_no_text_raises_model_error():
    model = BedrockModel(client=StubClient(text_response()))

    with pytest.raises(ModelError):
        model.respond("hi")
