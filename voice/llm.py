"""Streaming client for the local OpenAI-compatible model endpoint."""
from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator

import httpx

from .config import Settings

log = logging.getLogger("voice.llm")

# A spoken reply is deliberately capped short (LLM_MAX_TOKENS, 220 by default),
# but a tool call must fit its whole JSON argument object in the same budget.
# A complete delegation instruction is routinely 300-500 tokens, so with the
# spoken cap the acknowledgement streamed fine while the tool-call arguments
# were cut off mid-string (finish_reason="length") and could never be parsed.
# Tool-enabled turns therefore always get at least this much room.
TOOL_OUTPUT_MIN_TOKENS = 1024


class LLMError(RuntimeError):
    pass


def _safe_error(text: str, settings: Settings) -> str:
    if settings.llm_api_key:
        text = text.replace(settings.llm_api_key, "***")
    return " ".join(text.split())[:600]


async def stream_chat(
    settings: Settings,
    messages: list[dict],
    metrics: dict | None = None,
    tools: list[dict] | None = None,
) -> AsyncIterator[str]:
    """Yield content deltas from ``/chat/completions``.

    Reasoning tokens (if the server emits them despite reasoning_effort=none)
    are deliberately not spoken. ``metrics`` receives timings/usage in place.
    """
    metrics = metrics if metrics is not None else {}
    url = f"{settings.llm_base_url}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if settings.llm_api_key:
        headers["Authorization"] = f"Bearer {settings.llm_api_key}"
    payload: dict = {
        "model": settings.llm_model,
        "messages": messages,
        "stream": True,
        "temperature": settings.llm_temperature,
        "max_tokens": (
            max(settings.llm_max_tokens, TOOL_OUTPUT_MIN_TOKENS)
            if tools
            else settings.llm_max_tokens
        ),
        "top_p": 0.9,
    }
    if settings.llm_reasoning_effort and settings.llm_reasoning_effort.lower() not in {"default", "model"}:
        payload["reasoning_effort"] = settings.llm_reasoning_effort
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    start = time.perf_counter()
    call_acc: dict[int, dict] = {}
    timeout = httpx.Timeout(connect=8.0, read=90.0, write=15.0, pool=8.0)
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            async with client.stream("POST", url, headers=headers, json=payload) as response:
                if response.status_code != 200:
                    body = _safe_error((await response.aread()).decode("utf-8", "replace"), settings)
                    raise LLMError(f"local model returned HTTP {response.status_code}: {body}")
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if "error" in obj:
                        raise LLMError(f"local model stream error: {_safe_error(str(obj['error']), settings)}")
                    if isinstance(obj.get("usage"), dict):
                        metrics["usage"] = obj["usage"]
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    if choice.get("finish_reason"):
                        metrics["finish_reason"] = choice["finish_reason"]
                    delta = choice.get("delta") or {}
                    for tc in delta.get("tool_calls") or []:
                        idx = int(tc.get("index", 0))
                        acc = call_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            acc["id"] = str(tc["id"])
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            acc["name"] += str(fn["name"])
                        raw_arguments = fn.get("arguments")
                        # A few OpenAI-compatible servers send already-parsed
                        # objects instead of the usual JSON string. Accept both.
                        if isinstance(raw_arguments, (dict, list)):
                            raw_arguments = json.dumps(raw_arguments, ensure_ascii=False)
                        if raw_arguments:
                            acc["arguments"] += str(raw_arguments)
                    content = delta.get("content")
                    if content:
                        if "ttft_ms" not in metrics:
                            metrics["ttft_ms"] = round((time.perf_counter() - start) * 1000, 1)
                        metrics["chunks"] = metrics.get("chunks", 0) + 1
                        yield content
    except LLMError:
        raise
    except httpx.HTTPError as exc:
        raise LLMError(f"could not reach the local model endpoint: {type(exc).__name__}: {_safe_error(str(exc), settings)}") from exc
    finally:
        metrics["llm_total_ms"] = round((time.perf_counter() - start) * 1000, 1)
        parsed: list[dict] = []
        for idx in sorted(call_acc):
            acc = call_acc[idx]
            if not acc["name"]:
                continue
            try:
                args = json.loads(acc["arguments"] or "{}")
                if not isinstance(args, dict):
                    raise ValueError("arguments must be an object")
            except Exception as exc:  # noqa: BLE001
                args = {"__parse_error__": str(exc)[:200]}
                log.warning(
                    "tool call %s has unusable arguments (finish_reason=%s, chars=%d): %s",
                    acc["name"],
                    metrics.get("finish_reason"),
                    len(acc["arguments"]),
                    str(exc)[:160],
                )
            parsed.append(
                {
                    "id": acc["id"] or f"call_{idx}_{int(start * 1000)}",
                    "name": acc["name"],
                    "arguments": args,
                }
            )
        if parsed:
            metrics["tool_calls"] = parsed
