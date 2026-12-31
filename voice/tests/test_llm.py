"""Tests for the streaming presence-model client's tool-call handling."""
from __future__ import annotations

import json
import logging
from dataclasses import replace

import pytest

import voice.llm as llm_module
from voice.config import Settings
from voice.text import VOICE_DELEGATE_TOOL


def make_settings(**overrides) -> Settings:
    settings = replace(
        Settings.from_env(),
        llm_max_tokens=220,
        llm_reasoning_effort="none",
        llm_api_key="test-key",
    )
    return replace(settings, **overrides)


class FakeResponse:
    status_code = 200

    def __init__(self, lines: list[str]):
        self._lines = lines

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def aread(self) -> bytes:
        return b""

    async def aiter_lines(self):
        for line in self._lines:
            yield line


class FakeAsyncClient:
    lines: list[str] = []
    captured: dict = {}

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def stream(self, method, url, headers=None, json=None):
        FakeAsyncClient.captured.clear()
        FakeAsyncClient.captured.update(
            {
                "method": method,
                "url": url,
                "headers": headers,
                "payload": json,
            }
        )
        return FakeResponse(FakeAsyncClient.lines)


@pytest.fixture
def fake_http(monkeypatch):
    def install(lines: list[dict | str]) -> dict:
        FakeAsyncClient.lines = [
            "data: [DONE]" if line == "[DONE]" else "data: " + json.dumps(line) for line in lines
        ]
        FakeAsyncClient.captured = {}
        monkeypatch.setattr(llm_module.httpx, "AsyncClient", FakeAsyncClient)
        return FakeAsyncClient.captured

    return install


def delta_chunk(delta: dict, finish_reason: str | None = None) -> dict:
    return {"choices": [{"delta": delta, "finish_reason": finish_reason}]}


def tool_chunk(index: int, *, call_id=None, name=None, arguments=None) -> dict:
    function: dict = {}
    if name is not None:
        function["name"] = name
    if arguments is not None:
        function["arguments"] = arguments
    call: dict = {"index": index, "type": "function", "function": function}
    if call_id is not None:
        call["id"] = call_id
    return delta_chunk({"tool_calls": [call]})


async def collect(settings: Settings, tools=None) -> tuple[str, dict]:
    metrics: dict = {}
    chunks = []
    async for delta in llm_module.stream_chat(
        settings,
        [{"role": "user", "content": "Build the game."}],
        metrics,
        tools=tools,
    ):
        chunks.append(delta)
    return "".join(chunks), metrics


@pytest.mark.asyncio
async def test_tool_turn_gets_enough_output_budget_and_split_arguments_parse(fake_http):
    captured = fake_http(
        [
            delta_chunk({"content": "On it."}),
            tool_chunk(0, call_id="call_1", name="delegate_coding_task", arguments=""),
            tool_chunk(0, arguments='{"instruction": "Build a '),
            tool_chunk(0, arguments='jungle FPS."}'),
            delta_chunk({}, finish_reason="tool_calls"),
            {"usage": {"completion_tokens": 392}},
            "[DONE]",
        ]
    )
    text, metrics = await collect(make_settings(), tools=[VOICE_DELEGATE_TOOL])

    assert text == "On it."
    payload = captured["payload"]
    assert payload["max_tokens"] == llm_module.TOOL_OUTPUT_MIN_TOKENS
    assert payload["tools"] == [VOICE_DELEGATE_TOOL]
    assert payload["tool_choice"] == "auto"
    assert metrics["finish_reason"] == "tool_calls"
    assert metrics["tool_calls"] == [
        {
            "id": "call_1",
            "name": "delegate_coding_task",
            "arguments": {"instruction": "Build a jungle FPS."},
        }
    ]


@pytest.mark.asyncio
async def test_plain_chat_keeps_the_spoken_reply_cap(fake_http):
    captured = fake_http(
        [
            delta_chunk({"content": "Hello."}),
            delta_chunk({}, finish_reason="stop"),
            "[DONE]",
        ]
    )
    text, metrics = await collect(make_settings())

    assert text == "Hello."
    assert captured["payload"]["max_tokens"] == 220
    assert "tools" not in captured["payload"]
    assert metrics["finish_reason"] == "stop"


@pytest.mark.asyncio
async def test_a_larger_configured_token_limit_is_not_lowered(fake_http):
    captured = fake_http([delta_chunk({}, finish_reason="stop"), "[DONE]"])
    await collect(make_settings(llm_max_tokens=1500), tools=[VOICE_DELEGATE_TOOL])
    assert captured["payload"]["max_tokens"] == 1500


@pytest.mark.asyncio
async def test_already_structured_tool_arguments_are_accepted(fake_http):
    fake_http(
        [
            tool_chunk(0, call_id="call_2", name="delegate_coding_task", arguments={"instruction": "Do the thing."}),
            delta_chunk({}, finish_reason="tool_calls"),
            "[DONE]",
        ]
    )
    _, metrics = await collect(make_settings(), tools=[VOICE_DELEGATE_TOOL])

    assert metrics["tool_calls"][0]["arguments"] == {"instruction": "Do the thing."}


@pytest.mark.asyncio
async def test_truncated_tool_arguments_are_reported_not_silently_dropped(fake_http, caplog):
    fake_http(
        [
            delta_chunk({"content": "On it."}),
            tool_chunk(0, call_id="call_3", name="delegate_coding_task", arguments='{"instruction": "cut off'),
            delta_chunk({}, finish_reason="length"),
            "[DONE]",
        ]
    )
    with caplog.at_level(logging.WARNING, logger="voice.llm"):
        _, metrics = await collect(make_settings(), tools=[VOICE_DELEGATE_TOOL])

    call = metrics["tool_calls"][0]
    assert call["id"] == "call_3"
    assert call["name"] == "delegate_coding_task"
    assert "parse_error" in next(iter(call["arguments"]))
    assert metrics["finish_reason"] == "length"
    assert any("unusable arguments" in record.message and "length" in record.getMessage() for record in caplog.records)
