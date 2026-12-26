"""OpenAI-compatible streaming completions with incremental tool calls."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx

from harness.safety import redact
from voice.config import Settings


@dataclass
class ToolCall:
    id: str
    name: str
    raw_arguments: str
    arguments: dict[str, Any] = field(default_factory=dict)
    args_error: str | None = None
    done: bool = False

    def as_openai(self) -> dict:
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.raw_arguments or "{}"},
        }


@dataclass
class CompletionResult:
    content: str = ""
    reasoning: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = ""
    usage: dict = field(default_factory=dict)
    first_delta_ms: float | None = None
    total_ms: float = 0.0
    model: str = ""
    error: str | None = None


DeltaCallback = Callable[[str, str], Awaitable[None]]


async def stream_completion(
    settings: Settings,
    messages: list[dict],
    tools: list[dict] | None = None,
    *,
    temperature: float = 0.25,
    max_tokens: int = 1800,
    reasoning_effort: str | None = None,
    model: str | None = None,
    on_delta: DeltaCallback | None = None,
    cancel_event=None,
) -> CompletionResult:
    """One model step. Returns text and/or parsed tool calls."""
    result = CompletionResult(model=model or settings.llm_model)
    headers = {"Content-Type": "application/json"}
    if settings.llm_api_key:
        headers["Authorization"] = f"Bearer {settings.llm_api_key}"
    payload: dict[str, Any] = {
        "model": model or settings.llm_model,
        "messages": messages,
        "stream": True,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "top_p": 0.9,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    effort = reasoning_effort if reasoning_effort is not None else settings.harness_reasoning_effort
    if effort and effort.lower() not in {"default", "model"}:
        payload["reasoning_effort"] = effort

    start = time.perf_counter()
    timeout = httpx.Timeout(connect=8.0, read=300.0, write=20.0, pool=8.0)
    call_acc: dict[int, ToolCall] = {}
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            async with client.stream(
                "POST", f"{settings.llm_base_url}/chat/completions", headers=headers, json=payload
            ) as response:
                if response.status_code != 200:
                    body = await response.aread()
                    text = body.decode("utf-8", "replace")
                    result.error = redact(
                        f"local model returned HTTP {response.status_code}: {text[:700]}",
                        [settings.llm_api_key],
                    )
                    return result
                async for line in response.aiter_lines():
                    if cancel_event is not None and cancel_event.is_set():
                        result.error = "cancelled"
                        break
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(obj.get("error"), dict):
                        result.error = redact(str(obj["error"])[:700], [settings.llm_api_key])
                        continue
                    if isinstance(obj.get("usage"), dict):
                        result.usage = obj["usage"]
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    delta = choice.get("delta") or {}
                    if choice.get("finish_reason"):
                        result.finish_reason = str(choice["finish_reason"])
                    if delta.get("content"):
                        if result.first_delta_ms is None:
                            result.first_delta_ms = round((time.perf_counter() - start) * 1000, 1)
                        text = str(delta["content"])
                        result.content += text
                        if on_delta is not None:
                            await on_delta("content", text)
                    if delta.get("reasoning_content"):
                        if result.first_delta_ms is None:
                            result.first_delta_ms = round((time.perf_counter() - start) * 1000, 1)
                        text = str(delta["reasoning_content"])
                        result.reasoning += text
                        if on_delta is not None:
                            await on_delta("reasoning", text)
                    for tc in delta.get("tool_calls") or []:
                        idx = int(tc.get("index", 0))
                        if idx not in call_acc:
                            call_acc[idx] = ToolCall(id="", name="", raw_arguments="")
                        acc = call_acc[idx]
                        if tc.get("id"):
                            acc.id = str(tc["id"])
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            acc.name += str(fn["name"])
                        if fn.get("arguments"):
                            acc.raw_arguments += str(fn["arguments"])
    except httpx.HTTPError as exc:
        if not result.tool_calls and not result.content:
            result.error = redact(f"model endpoint error: {type(exc).__name__}: {exc}", [settings.llm_api_key])
    except Exception as exc:  # noqa: BLE001
        result.error = redact(f"model step failed: {type(exc).__name__}: {exc}", [settings.llm_api_key])
    finally:
        result.total_ms = round((time.perf_counter() - start) * 1000, 1)

    for idx in sorted(call_acc):
        call = call_acc[idx]
        if not call.id:
            call.id = f"call_{idx}_{int(start * 1000)}"
        try:
            parsed = json.loads(call.raw_arguments or "{}")
            if not isinstance(parsed, dict):
                raise ValueError("arguments must be a JSON object")
            call.arguments = parsed
        except Exception as exc:  # noqa: BLE001
            call.args_error = str(exc)[:200]
            call.arguments = {}
        result.tool_calls.append(call)
    return result


def tool_result_message(call: ToolCall, content: str) -> dict:
    return {"role": "tool", "tool_call_id": call.id, "content": content}

