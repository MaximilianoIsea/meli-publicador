import json

import anthropic
import httpx2
import pytest
from anthropic import DefaultHttpxClient

from helpers import vision_result
from meli.agents.claude import AgentError
from meli.agents.vision import VisionAgent
from meli.ingest.images import PreparedImage

IMAGES = [PreparedImage("frente.jpg", "image/jpeg", "AAAA"), PreparedImage("dorso.jpg", "image/jpeg", "BBBB")]


def message(text: str, stop_reason: str = "end_turn") -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": text}] if text else [],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 3200, "output_tokens": 450},
    }


def make_agent(handler) -> tuple[VisionAgent, list]:
    requests = []

    def record(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return handler(request)

    client = anthropic.Anthropic(
        api_key="sk-ant-test",
        max_retries=0,
        http_client=DefaultHttpxClient(transport=httpx2.MockTransport(record)),
    )
    return VisionAgent(client, model="claude-opus-5-5", effort="high"), requests


def test_analyze_returns_validated_result_and_sends_expected_request():
    expected = vision_result()
    agent, requests = make_agent(lambda r: httpx2.Response(200, json=message(expected.model_dump_json())))

    outcome = agent.analyze(IMAGES, "estado: usado")

    assert outcome.result == expected
    assert (outcome.input_tokens, outcome.output_tokens) == (3200, 450)
    body = json.loads(requests[0].content)
    assert body["model"] == "claude-opus-5-5"
    assert body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in requests[0].headers["anthropic-beta"]
    assert body["output_config"]["effort"] == "high"
    assert body["output_config"]["format"]["type"] == "json_schema"
    content = body["messages"][0]["content"]
    assert [c["type"] for c in content] == ["text", "image", "text", "image", "text"]
    assert content[0]["text"] == "Imagen 1 (frente.jpg):"
    assert "estado: usado" in content[-1]["text"]


def test_refusal_is_reported_as_vision_error():
    agent, _ = make_agent(lambda r: httpx2.Response(200, json=message("", stop_reason="refusal")))
    with pytest.raises(AgentError, match="rechazo"):
        agent.analyze(IMAGES, None)


def test_truncated_response_is_reported():
    agent, _ = make_agent(lambda r: httpx2.Response(200, json=message('{"product_type":', stop_reason="max_tokens")))
    with pytest.raises(AgentError, match="incompleta"):
        agent.analyze(IMAGES, None)


def test_invalid_api_key_has_actionable_message():
    error = {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}
    agent, _ = make_agent(lambda r: httpx2.Response(401, json=error))
    with pytest.raises(AgentError, match="meli setup"):
        agent.analyze(IMAGES, None)


def test_rate_limit_has_actionable_message():
    error = {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}
    agent, _ = make_agent(lambda r: httpx2.Response(429, json=error))
    with pytest.raises(AgentError, match="unos minutos"):
        agent.analyze(IMAGES, None)


def test_no_images_is_rejected_without_calling_the_api():
    agent, requests = make_agent(lambda r: httpx2.Response(500))
    with pytest.raises(AgentError):
        agent.analyze([], None)
    assert requests == []
