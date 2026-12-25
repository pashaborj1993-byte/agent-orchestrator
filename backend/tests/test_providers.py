"""The exact requests we send to OpenAI and Anthropic, checked against a local fake server.

Catches what a mock model can't: request shapes the providers reject, and lost token counts.
"""

import json
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from typing import Any

import pytest

from orchestrator.agents.schemas import Plan, WorkerStep
from orchestrator.config import Settings
from orchestrator.llm.base import AllProvidersFailedError, TokenUsage, collect_usage
from orchestrator.llm.factory import build_llm

STEP = json.dumps(
    {
        "thought": "t",
        "action": "finish",
        "tool": "",
        "tool_input": "",
        "content": "the result",
        "confidence": 0.8,
    }
)


class FakeProvider:
    """Answers like either API, depending on the path."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.text = STEP
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                fake.requests.append(body)
                anthropic = self.path.endswith("/messages")
                reply = json.dumps(
                    fake.anthropic(body) if anthropic else fake.openai(body)
                ).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *_: object) -> None: ...

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        Thread(target=self.server.serve_forever, daemon=True).start()

    def anthropic(self, body: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
            "content": [{"type": "text", "text": self.text}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 20},
        }  # fmt: skip

    def openai(self, body: dict[str, Any]) -> dict[str, Any]:
        message = {"role": "assistant", "content": self.text, "refusal": None}
        return {
            "id": "c1", "object": "chat.completion", "created": 0, "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        }  # fmt: skip


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeProvider]:
    f = FakeProvider()
    monkeypatch.setenv("ANTHROPIC_API_URL", f.url)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f.url)
    monkeypatch.setenv("OPENAI_API_BASE", f.url + "/v1")
    yield f
    f.server.shutdown()


def settings(provider: str) -> Settings:
    return Settings(llm_providers=provider, openai_api_key="test", anthropic_api_key="test")


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
async def test_answer_and_token_counts(fake: FakeProvider, provider: str) -> None:
    s = settings(provider)
    with collect_usage() as used:
        step = await build_llm(s).structured("system", "user", WorkerStep)
    assert step.content == "the result"
    model = s.openai_model if provider == "openai" else s.anthropic_model
    assert used == [TokenUsage(model, 100, 20)]


async def test_openai_compatible_service(
    fake: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENAI_API_BASE")
    s = settings("openai").model_copy(
        update={
            "openai_compatible_url": fake.url + "/v1",
            "openai_model": "openai/some-model",
            "model_prices": {"openai/some-model": (1.0, 5.0)},
        }
    )
    step = await build_llm(s).structured("system", "user", WorkerStep)
    assert step.content == "the result"
    assert fake.requests[0]["model"] == "openai/some-model"


async def test_anthropic_request_uses_schema_output_not_forced_tools(fake: FakeProvider) -> None:
    # Claude Sonnet 5.5 answers 400 to a forced tool_choice.
    s = settings("anthropic")
    await build_llm(s).structured("system", "user", WorkerStep)
    [req] = fake.requests
    assert "tool_choice" not in req
    assert req["output_config"]["format"]["type"] == "json_schema"
    assert req["max_tokens"] == s.llm_max_output_tokens


async def test_openai_request_is_a_valid_strict_schema(fake: FakeProvider) -> None:
    s = settings("openai")
    await build_llm(s).structured("system", "user", WorkerStep)
    [req] = fake.requests
    fmt = req["response_format"]["json_schema"]
    assert fmt["strict"] is True
    # Strict schemas need every field listed as required, and no default values.
    assert set(fmt["schema"]["required"]) == set(fmt["schema"]["properties"])
    assert fmt["schema"]["additionalProperties"] is False
    assert '"default"' not in json.dumps(fmt["schema"])
    assert req["max_completion_tokens"] == s.llm_max_output_tokens


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
async def test_unusable_answer_fails_but_is_still_paid_for(
    fake: FakeProvider, provider: str
) -> None:
    fake.text = "Sorry, I can't"
    with collect_usage() as used, pytest.raises(AllProvidersFailedError):
        await build_llm(settings(provider)).structured("system", "user", WorkerStep)
    assert [u.output_tokens for u in used] == [20]


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
async def test_only_the_first_of_several_steps_counts(fake: FakeProvider, provider: str) -> None:
    fake.text = STEP + "\n" + STEP.replace("the result", "an imagined later step")
    step = await build_llm(settings(provider)).structured("system", "user", WorkerStep)
    assert step.content == "the result"


async def test_openai_nested_schema_is_strict_too(fake: FakeProvider) -> None:
    subtask = {"worker": "coder", "instruction": "do it"}
    fake.text = json.dumps({"rationale": "r", "subtasks": [subtask]})
    plan = await build_llm(settings("openai")).structured("system", "user", Plan)
    assert plan.subtasks[0].instruction == "do it"
    schema = fake.requests[0]["response_format"]["json_schema"]["schema"]
    item = schema["properties"]["subtasks"]["items"]
    if "$ref" in item:
        item = schema["$defs"]["Subtask"]
    assert item["additionalProperties"] is False
    assert set(item["required"]) == {"worker", "instruction"}
