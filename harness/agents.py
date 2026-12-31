"""Mox's own agent runtime: Foreman → Implementer → optional Reviewer."""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness.model import CompletionResult, ToolCall, stream_completion
from harness.safety import CheckpointStore, Workspace, redact
from harness.tools import (
    FOREMAN_TOOLS,
    IMPLEMENTER_TOOLS,
    REVIEWER_TOOLS,
    ToolRuntime,
)
from harness.twitch import TwitchStream
from voice.config import Settings


class HarnessError(RuntimeError):
    pass


@dataclass
class AgentRecord:
    id: str
    role: str
    name: str
    model: str
    status: str = "standby"
    activity: str = "Waiting for a task"
    tokens_in: int = 0
    tokens_out: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    llm_calls: int = 0
    tool_calls: int = 0
    context_tokens: int = 0
    last_latency_ms: float | None = None
    last_ttft_ms: float | None = None
    started_at: float | None = None

    def reset_for_task(self) -> None:
        self.status = "standby"
        self.activity = "Waiting for a task"
        self.tokens_in = 0
        self.tokens_out = 0
        self.cached_tokens = 0
        self.reasoning_tokens = 0
        self.llm_calls = 0
        self.tool_calls = 0
        self.context_tokens = 0
        self.last_latency_ms = None
        self.last_ttft_ms = None
        self.started_at = None

    def public(self) -> dict:
        return {
            "id": self.id,
            "role": self.role,
            "name": self.name,
            "model": self.model,
            "status": self.status,
            "activity": self.activity,
            "tokensIn": self.tokens_in,
            "tokensOut": self.tokens_out,
            "cachedTokens": self.cached_tokens,
            "reasoningTokens": self.reasoning_tokens,
            "llmCalls": self.llm_calls,
            "toolCalls": self.tool_calls,
            "contextTokens": self.context_tokens,
            "lastLatencyMs": self.last_latency_ms,
            "lastTtftMs": self.last_ttft_ms,
            "startedAt": self.started_at,
        }


@dataclass
class TaskRecord:
    id: str
    instruction: str
    source: str
    created_at: float
    updated_at: float
    status: str = "queued"
    phase: str = "planning"
    current_agent_id: str | None = None
    plan: str = ""
    result: str = ""
    review: str = ""
    verdict: str = ""
    review_round: int = 0
    max_review_rounds: int = 0
    rounds: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    changes: dict[str, str] = field(default_factory=dict)
    baselines: dict[str, str] = field(default_factory=dict)
    checkpoints: list[dict] = field(default_factory=list)
    test_outputs: list[dict] = field(default_factory=list)
    approval_id: str | None = None
    cancel_requested: bool = False
    agents_used: list[str] = field(default_factory=list)
    restart_requested: bool = False
    restart_reason: str = ""
    restart_status: str = ""  # "" | pending | scheduled | skipped

    def public(self) -> dict:
        return {
            "id": self.id,
            "instruction": self.instruction,
            "source": self.source,
            "status": self.status,
            "phase": self.phase,
            "currentAgentId": self.current_agent_id,
            "plan": self.plan,
            "result": self.result,
            "review": self.review,
            "verdict": self.verdict,
            "reviewRound": self.review_round,
            "maxReviewRounds": self.max_review_rounds,
            "rounds": [dict(round_record) for round_record in self.rounds],
            "error": self.error,
            "changes": dict(self.changes),
            "checkpoints": list(self.checkpoints),
            "testOutputs": list(self.test_outputs[-6:]),
            "approvalId": self.approval_id,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "restartRequested": self.restart_requested,
            "restartReason": self.restart_reason,
            "restartStatus": self.restart_status,
        }


@dataclass
class AgentResult:
    text: str
    steps: int
    messages: list[dict]


class HarnessRuntime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.workspace = Workspace(settings.workspace_root)
        self.checkpoints = CheckpointStore(self.workspace)
        self.tools = ToolRuntime(self, self.workspace, self.checkpoints, settings)
        self.secrets = [settings.llm_api_key, settings.token, settings.twitch_stream_key]
        self.model = settings.llm_model
        self.agents: dict[str, AgentRecord] = {
            "presence": AgentRecord("presence", "Voice presence", "Mox", self.model, status="online", activity="Voice room"),
            "foreman": AgentRecord("foreman", "Foreman", "Mox Foreman", self.model),
            "implementer": AgentRecord("implementer", "Implementer", "Mox Implementer", self.model),
            "reviewer": AgentRecord("reviewer", "Reviewer", "Mox Reviewer", self.model),
        }
        self.task: TaskRecord | None = None
        self.tasks: dict[str, TaskRecord] = {}
        self._runner: asyncio.Task | None = None
        self._task_seq = 0
        self._event_seq = 0
        self._activity_seq = 0
        self._subscribers: set[asyncio.Queue] = set()
        self.activity_log: deque[dict] = deque(maxlen=160)
        self.approvals: dict[str, dict] = {}
        self._approval_seq = 0
        self.streams: dict[str, dict] = {}
        self.loop: asyncio.AbstractEventLoop | None = None
        self.stream = TwitchStream(settings, self)

    # ------------------------------------------------------------- transport
    def subscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.add(queue)
        self.loop = asyncio.get_running_loop()

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    def publish(self, event_type: str, payload: dict | None = None) -> None:
        self._event_seq += 1
        event = {"type": event_type, "seq": self._event_seq, "ts": time.time(), **(payload or {})}
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except Exception:  # noqa: BLE001
                pass

    def _agent_public(self, agent_id: str) -> dict:
        return self.agents[agent_id].public()

    async def _update_agent(self, agent_id: str, **changes: Any) -> None:
        agent = self.agents[agent_id]
        for key, value in changes.items():
            setattr(agent, key, value)
        self.publish("harness.agent", {"agent": agent.public()})

    async def _update_task(self, task: TaskRecord, **changes: Any) -> None:
        for key, value in changes.items():
            setattr(task, key, value)
        task.updated_at = time.time()
        self.publish("harness.task", {"task": task.public()})

    def _activity(
        self, actor: str, role: str, kind: str, title: str, detail: str = "", tone: str = "info"
    ) -> dict:
        self._activity_seq += 1
        item = {
            "id": f"act-{self._activity_seq}",
            "ts": time.time(),
            "actor": actor,
            "role": role,
            "kind": kind,
            "title": redact(title, self.secrets)[:300],
            "detail": redact(detail, self.secrets)[:1400],
            "tone": tone,
        }
        self.activity_log.append(item)
        self.publish("harness.activity", {"activity": item})
        return item

    def snapshot(self) -> dict:
        return {
            "type": "harness.hello",
            "workspace": {"name": self.workspace.root.name, "path": str(self.workspace.root)},
            "agents": [a.public() for a in self.agents.values()],
            "task": self.task.public() if self.task else None,
            "approvals": self.pending_approvals,
            "activity": list(self.activity_log)[-40:],
            "stream": self.stream_status(),
            "config": {
                "reviewer": self.settings.harness_reviewer,
                "reviewRounds": self.settings.harness_review_rounds,
                "maxSteps": self.settings.harness_max_steps,
                "foremanSteps": self.settings.harness_foreman_steps,
                "model": self.model,
            },
        }

    # --------------------------------------------------------------- task API
    def is_busy(self) -> bool:
        return self._runner is not None and not self._runner.done()

    def submit_task(self, instruction: str, source: str = "studio") -> TaskRecord:
        text = " ".join(str(instruction or "").split()).strip()
        if not text:
            raise HarnessError("the task is empty")
        if len(text) > 4000:
            raise HarnessError("the task is too long (4000 characters max)")
        if self.is_busy():
            raise HarnessError("Mox is already working on a task; let it finish or cancel it first")
        self._task_seq += 1
        now = time.time()
        task = TaskRecord(
            id=f"task-{self._task_seq:03d}",
            instruction=text,
            source=source,
            created_at=now,
            updated_at=now,
            max_review_rounds=self.settings.harness_review_rounds if self.settings.harness_reviewer else 0,
        )
        self.task = task
        self.tasks[task.id] = task
        for agent_id in ("foreman", "implementer", "reviewer"):
            self.agents[agent_id].reset_for_task()
            self.agents[agent_id].model = self.model
            self.publish("harness.agent", {"agent": self.agents[agent_id].public()})
        self.streams.clear()
        self.publish("harness.task", {"task": task.public()})
        self._activity("system", "Studio", "task", "New assignment", text, "info")
        self._runner = asyncio.create_task(self._run_wrapper(task), name=f"harness-{task.id}")
        return task

    def cancel_task(self) -> None:
        task = self.task
        if task is None or not self.is_busy():
            return
        task.cancel_requested = True
        self.loop = asyncio.get_running_loop()
        if self._runner is not None:
            self._runner.cancel()

    async def _run_wrapper(self, task: TaskRecord) -> None:
        try:
            await self._run_task(task)
        except asyncio.CancelledError:
            task.status = "cancelled"
            task.error = "cancelled by the user"
            task.updated_at = time.time()
            self.publish("harness.task", {"task": task.public()})
            self._activity("system", "Studio", "error", "Task cancelled", task.error, "warn")
            for aid in ("foreman", "implementer", "reviewer"):
                if self.agents[aid].status in {"running", "waiting"}:
                    await self._update_agent(aid, status="standby", activity="Cancelled")
        except Exception as exc:  # noqa: BLE001
            msg = redact(f"{type(exc).__name__}: {exc}", self.secrets)
            task.status = "failed"
            task.error = msg[:1600]
            task.updated_at = time.time()
            self.publish("harness.task", {"task": task.public()})
            self._activity("system", "Studio", "error", "Task failed", msg[:1200], "error")
            for aid in ("foreman", "implementer", "reviewer"):
                if self.agents[aid].status in {"running", "waiting"}:
                    await self._update_agent(aid, status="error", activity="Stopped on an error")
        finally:
            if task.restart_requested and task.restart_status == "pending":
                # A failed, cancelled or otherwise unfinished task must never
                # restart the app: half-applied changes would be loaded.
                await self._finish_restart(task, allowed=False)
            self._cancel_approvals_for_task(task)
            self._runner = None

    # ---------------------------------------------------------- checkpoints etc.
    async def ensure_task_checkpoint(self, task: TaskRecord, label: str) -> None:
        if task.checkpoints:
            return
        info = await asyncio.to_thread(self.checkpoints.create, task.id, label)
        task.checkpoints.append(info)
        await self._update_task(task)
        self._activity("system", "Studio", "checkpoint", "Checkpoint saved", f"{info['files']} files · {info['bytes'] // 1024} KB kept in .mox/checkpoints", "info")

    async def on_restart_requested(self, task: TaskRecord, reason: str) -> None:
        """Record a self-restart request; the runner decides when it may happen."""
        await self._update_task(
            task,
            restart_requested=True,
            restart_reason=reason[:300],
            restart_status="pending",
        )
        self._activity(
            task.current_agent_id or "system",
            self.agents[task.current_agent_id].role if task.current_agent_id else "Studio",
            "restart",
            "Self-restart requested",
            f"{reason[:300]} · Mox will restart after this task finishes and its review passes.",
            "warn",
        )

    def _changed_python_errors(self, task: TaskRecord) -> list[str]:
        errors: list[str] = []
        for rel in task.changes:
            if not rel.lower().endswith(".py"):
                continue
            path = self.workspace.root / rel
            try:
                compile(path.read_text(encoding="utf-8"), str(path), "exec")
            except (OSError, SyntaxError, ValueError) as exc:
                errors.append(f"{rel}: {exc}")
        return errors

    async def _finish_restart(self, task: TaskRecord, allowed: bool) -> None:
        if not task.restart_requested or task.restart_status != "pending":
            return
        if not allowed:
            await self._update_task(task, restart_status="skipped")
            self._activity(
                "system", "Studio", "restart", "Self-restart skipped",
                "The task did not finish with a clean review, so Mox kept the running version.",
                "warn",
            )
            return
        errors = self._changed_python_errors(task)
        if errors:
            await self._update_task(task, restart_status="skipped")
            self._activity(
                "system", "Studio", "restart", "Self-restart blocked",
                "Changed Python failed to compile: " + "; ".join(errors)[:800],
                "error",
            )
            return
        await self._update_task(task, restart_status="scheduled")
        self._activity(
            "system", "Studio", "restart", "Restarting to apply updates",
            f"{task.restart_reason} · {len(task.changes)} file(s) changed",
            "success",
        )
        self.publish(
            "harness.restart.requested",
            {
                "taskId": task.id,
                "reason": task.restart_reason,
                "files": sorted(task.changes),
                "verdict": task.verdict or "",
            },
        )

    async def on_file_changed(self, task: TaskRecord, path: str, diff: str, existed: bool) -> None:
        await self._update_task(task)

    # -------------------------------------------------------------- approvals
    @property
    def pending_approvals(self) -> list[dict]:
        return [
            {k: v for k, v in rec.items() if k != "future"}
            for rec in self.approvals.values()
            if not rec["future"].done()
        ]

    async def request_approval(self, task: TaskRecord, kind: str, title: str, detail: str, reason: str) -> bool:
        self._approval_seq += 1
        approval_id = f"approval-{self._approval_seq}"
        future = asyncio.get_running_loop().create_future()
        rec = {
            "id": approval_id,
            "kind": kind,
            "title": title,
            "detail": redact(detail, self.secrets)[:2500],
            "reason": redact(reason, self.secrets)[:600],
            "createdAt": time.time(),
            "future": future,
            "agentId": task.current_agent_id,
            "phase": task.phase,
            "taskId": task.id,
        }
        self.approvals[approval_id] = rec
        task.approval_id = approval_id
        old_phase = task.phase
        task.status = "waiting_approval"
        task.updated_at = time.time()
        self.publish("harness.approval.requested", {"approval": {k: v for k, v in rec.items() if k != "future"}})
        self.publish("harness.task", {"task": task.public()})
        if task.current_agent_id:
            self.publish("harness.agent", {"agent": self.agents[task.current_agent_id].public()})
        self._activity(
            task.current_agent_id or "system",
            self.agents[task.current_agent_id].role if task.current_agent_id else "Studio",
            "approval",
            title,
            f"{reason} · {detail[:500]}",
            "warn",
        )
        try:
            approved = bool(await future)
        except asyncio.CancelledError:
            if not future.done():
                future.cancel()
            raise
        finally:
            if not future.done():
                future.cancel()
        task.approval_id = None
        task.phase = old_phase
        task.status = old_phase
        task.updated_at = time.time()
        self.publish("harness.task", {"task": task.public()})
        return approved

    def resolve_approval(self, approval_id: str, decision: str) -> bool:
        rec = self.approvals.get(approval_id)
        if rec is None or rec["future"].done():
            return False
        approved = str(decision).lower() in {"approve", "approved", "yes", "allow"}
        rec["future"].set_result(approved)
        self.publish("harness.approval.resolved", {"approvalId": approval_id, "decision": "approved" if approved else "denied"})
        self._activity(
            rec.get("agentId") or "system",
            self.agents[rec["agentId"]].role if rec.get("agentId") else "Studio",
            "approval",
            "Approved" if approved else "Denied",
            rec["title"] + " · " + rec["detail"][:300],
            "success" if approved else "warn",
        )
        return True

    def _cancel_approvals_for_task(self, task: TaskRecord) -> None:
        for rec in self.approvals.values():
            if rec.get("taskId") == task.id and not rec["future"].done():
                rec["future"].set_result(False)

    # ------------------------------------------------------------- LLM streams
    def _stream_callback(self, agent: AgentRecord, step: int, task: TaskRecord):
        async def callback(channel: str, text: str) -> None:
            stream = self.streams.setdefault(agent.id, {"content": "", "reasoning": "", "step": step})
            if stream.get("step") != step:
                stream.update({"content": "", "reasoning": "", "step": step})
            if channel == "content":
                stream["content"] += text
            else:
                stream["reasoning"] += text
            self.publish("harness.llm.delta", {"agentId": agent.id, "channel": channel, "text": text, "step": step})
        return callback

    async def _agent_loop(
        self,
        task: TaskRecord,
        agent_id: str,
        phase: str,
        system_prompt: str,
        user_prompt: str,
        allowed_tools: tuple[str, ...],
        max_steps: int,
        max_tokens: int,
        temperature: float,
        final_instruction: str = "You have reached your step budget. Do not call any tools. "
        "Using what you have already gathered, return your final report now in plain text.",
    ) -> AgentResult:
        agent = self.agents[agent_id]
        messages: list[dict] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        if agent_id not in task.agents_used:
            task.agents_used.append(agent_id)
        await self._update_task(task, phase=phase, current_agent_id=agent_id)
        await self._update_agent(agent_id, status="running", started_at=time.time())
        schemas = self.tools.schemas(allowed_tools)
        last_content = ""
        budget_exhausted = False

        for step in range(1, max_steps + 1):
            if task.cancel_requested:
                raise asyncio.CancelledError()
            self.streams[agent_id] = {"content": "", "reasoning": "", "step": step}
            self.publish("harness.llm.reset", {"agentId": agent_id, "step": step})
            await self._update_agent(agent_id, status="running", activity=f"Step {step}: thinking")
            self._activity(agent_id, agent.role, "llm", f"LLM step {step}", f"Waiting for {self.model}…", "info")
            result: CompletionResult = await stream_completion(
                self.settings,
                messages,
                schemas,
                temperature=temperature,
                max_tokens=max_tokens,
                reasoning_effort=self.settings.harness_reasoning_effort,
                model=self.model,
                on_delta=self._stream_callback(agent, step, task),
            )
            if result.error:
                raise HarnessError(result.error)
            self._apply_usage(agent, result)
            self.publish("harness.agent", {"agent": agent.public()})
            self._activity(
                agent_id,
                agent.role,
                "llm",
                f"LLM step {step} complete",
                f"{result.usage.get('prompt_tokens', '?')} in · {result.usage.get('completion_tokens', '?')} out · {result.total_ms:.0f} ms · finish={result.finish_reason or 'stop'}",
                "info",
            )
            assistant_message: dict[str, Any] = {"role": "assistant", "content": result.content if result.content else None}
            if result.tool_calls:
                assistant_message["tool_calls"] = [c.as_openai() for c in result.tool_calls]
            messages.append(assistant_message)

            if not result.tool_calls:
                last_content = result.content.strip()
                break

            for call in result.tool_calls:
                outcome = await self._run_tool_call(task, agent, call, allowed_tools)
                payload = json.dumps(outcome, ensure_ascii=False)
                if len(payload) > 36000:
                    payload = payload[:35000] + '… [truncated by harness]"}'
                messages.append({"role": "tool", "tool_call_id": call.id, "content": payload})

            if step == max_steps:
                # Running out of tool steps is not a failed task. Keep what was
                # learned and give the agent one tool-free turn to deliver its
                # plan or report instead of throwing the whole task away.
                budget_exhausted = True
                self._activity(
                    agent_id, agent.role, "phase", "Step budget reached",
                    "Asking for the final report with tools disabled.", "warn",
                )
                break

        if not last_content:
            # Some models emit an empty final message, or run out of steps while
            # still calling tools. Ask for a plain final report once without
            # offering any tools, so it cannot keep exploring forever.
            messages.append({"role": "user", "content": final_instruction})
            self.streams[agent_id] = {"content": "", "reasoning": "", "step": max_steps + 1}
            self.publish("harness.llm.reset", {"agentId": agent_id, "step": max_steps + 1})
            result = await stream_completion(
                self.settings, messages, [], temperature=temperature, max_tokens=max_tokens,
                reasoning_effort=self.settings.harness_reasoning_effort, model=self.model,
                on_delta=self._stream_callback(agent, max_steps + 1, task),
            )
            if result.error:
                raise HarnessError(result.error)
            self._apply_usage(agent, result)
            self.publish("harness.agent", {"agent": agent.public()})
            last_content = result.content.strip()
            if result.tool_calls or not last_content:
                if budget_exhausted:
                    raise HarnessError(f"{agent.role} used its {max_steps}-step budget and did not produce a final report")
                raise HarnessError(f"{agent.role} did not produce a final report")
        return AgentResult(text=last_content, steps=step, messages=messages)

    def _apply_usage(self, agent: AgentRecord, result: CompletionResult) -> None:
        usage = result.usage or {}
        prompt = int(usage.get("prompt_tokens") or 0)
        completion = int(usage.get("completion_tokens") or 0)
        pdetails = usage.get("prompt_tokens_details") or {}
        cdetails = usage.get("completion_tokens_details") or {}
        agent.tokens_in += prompt
        agent.tokens_out += completion
        agent.cached_tokens += int(pdetails.get("cached_tokens") or 0)
        agent.reasoning_tokens += int(cdetails.get("reasoning_tokens") or 0)
        agent.context_tokens = prompt
        agent.llm_calls += 1
        agent.last_latency_ms = result.total_ms
        agent.last_ttft_ms = result.first_delta_ms

    def _summarize_tool(self, name: str, outcome: dict) -> str:
        if not outcome.get("ok"):
            return str(outcome.get("error") or "failed")[:240]
        res = outcome.get("result") or {}
        if name == "read_file":
            return f"{res.get('path')} · lines {res.get('start_line')}–{res.get('end_line')} of {res.get('total_lines')}"
        if name == "list_dir":
            return f"{res.get('path')} · {len(res.get('directories', []))} folders, {len(res.get('files', []))} files"
        if name == "glob":
            return f"{len(res.get('matches', []))} match(es) · {res.get('pattern')}"
        if name == "grep":
            return f"{len(res.get('matches', []))} match(es)"
        if name == "edit_file":
            return f"{res.get('path')} · {res.get('replacements')} replacement(s)"
        if name == "write_file":
            return f"{res.get('path')} · {res.get('bytes')} bytes"
        if name == "run_command":
            out = (res.get("output") or "").strip().replace("\r", "")
            tail = " · ".join(out.splitlines()[:2])[:180]
            return f"exit {res.get('exit_code')} · {tail or 'no output'}"
        if name == "request_self_restart":
            return "restart scheduled after this task"
        return json.dumps(res, ensure_ascii=False)[:200]

    async def _run_tool_call(self, task: TaskRecord, agent: AgentRecord, call: ToolCall, allowed_tools: tuple[str, ...]) -> dict:
        agent.tool_calls += 1
        desc = self.tools.describe_call(call.name, call.arguments)
        await self._update_agent(agent.id, activity=f"Tool: {desc}")
        self._activity(agent.id, agent.role, "tool", f"↳ {call.name}", desc, "tool")
        if call.name not in allowed_tools:
            outcome = {"ok": False, "error": f"tool '{call.name}' is not available to {agent.role}"}
        elif call.args_error:
            outcome = {"ok": False, "error": f"invalid tool arguments: {call.args_error}"}
        else:
            outcome = await self.tools.execute(call.name, call.arguments, task)
        self._activity(
            agent.id,
            agent.role,
            "result",
            f"{'✓' if outcome.get('ok') else '✗'} {call.name}",
            self._summarize_tool(call.name, outcome),
            "success" if outcome.get("ok") else "error",
        )
        if call.name == "run_command" and outcome.get("ok"):
            res = outcome.get("result") or {}
            task.test_outputs.append(
                {
                    "command": str(call.arguments.get("command", ""))[:500],
                    "exit_code": res.get("exit_code"),
                    "success": bool(res.get("success")),
                    "output": str(res.get("output", ""))[:2500],
                }
            )
        await self._update_agent(agent.id, tool_calls=agent.tool_calls, status="running", activity="Thinking about the result")
        return outcome

    # --------------------------------------------------------------- prompts
    def _foreman_prompt(self, task: TaskRecord) -> tuple[str, str]:
        system = (
            "You are Mox's Foreman, a senior software engineer planning work inside a local project. "
            "You have read-only tools. Inspect only the files needed to understand the task and project conventions. "
            "Use at most three or four tool calls; as soon as you know enough, stop calling tools and write the plan. "
            "Do not try to edit files or run arbitrary commands. Then produce a concise, concrete plan of two to five steps "
            "for an Implementer who has read/edit/write/test tools. Name the key files and the verification command. "
            "Favor the smallest robust change. Do not ask the user questions; make sensible decisions. "
            "Never request secrets, credential files or anything outside the workspace."
        )
        user = f"Workspace: {self.workspace.root.name}\n\nUser task:\n{task.instruction}\n\nReturn the plan as plain text."
        return system, user

    def _implementer_prompt(
        self, task: TaskRecord, revision_round: int = 1, review_feedback: str = ""
    ) -> tuple[str, str]:
        system = (
            "You are Mox's Implementer, an autonomous senior software engineer with tools for reading, editing and testing a local project. "
            "Complete the task end-to-end. Use tools rather than guessing. "
            "Rules: read a file before editing it; prefer edit_file with an exact unique old_text; use write_file only for new files or full rewrites; "
            "make focused changes that match the project's style; never read .env files, credentials or paths outside the workspace; "
            "never claim a test passed unless you ran it and saw the output. "
            "Use run_command for routine test/typecheck commands (they run automatically); other commands may wait for human approval. "
            "If a command is denied, do not try to work around the policy. "
            "If the workspace is Mox's own project and you change her code, run the relevant tests, then call "
            "request_self_restart with a short reason so the running app reloads your changes. "
            "When the task is complete, stop calling tools and give a concise final report: changed files, tests run and their result, and risks. "
            "Do not ask the user for permission; the harness handles approvals."
        )
        if revision_round > 1:
            system += (
                " This is a review-remediation pass. Treat the Reviewer's findings as the work queue: "
                "fix every concrete issue, keep changes focused, and re-run the relevant checks. "
                "Do not revert or rewrite unrelated working code."
            )
        user = (
            f"Workspace: {self.workspace.root.name}\n\nTask:\n{task.instruction}\n\n"
            f"Foreman's plan:\n{task.plan or '(no plan provided)'}\n\n"
        )
        if revision_round > 1:
            user += (
                f"Your previous attempt (round {revision_round - 1}) was reviewed and did not pass.\n\n"
                f"Previous implementation report:\n{task.result or '(none)'}\n\n"
                f"Reviewer feedback to address:\n{review_feedback or '(no review text provided)'}\n\n"
                "Fix the concrete issues above, verify them, then finish with a short report of what changed and what you ran."
            )
        else:
            user += "Work autonomously now. Finish with a short final report."
        return system, user

    def _reviewer_prompt(self, task: TaskRecord, round_no: int = 1, previous_review: str = "") -> tuple[str, str]:
        system = (
            "You are Mox's Reviewer, an independent skeptical code reviewer. You cannot edit files. "
            "Inspect the changes below and, if useful, read surrounding files or rerun routine tests. "
            "Look for correctness bugs, regressions, security issues, missing tests, and whether the task was actually satisfied. "
            "Start your response with exactly one verdict word: PASS, CONCERNS or FAIL. Then give at most four short reasons with file names. "
            "Do not invent problems just to seem useful."
        )
        diffs = "\n\n".join(td for td in task.changes.values())[:30000]
        tests = "\n".join(
            f"$ {t['command']} -> exit {t['exit_code']}\n{t['output'][:1000]}" for t in task.test_outputs[-4:]
        )[:8000]
        user = (
            f"Task:\n{task.instruction}\n\nImplementation summary:\n{task.result or '(none)'}\n\n"
            f"Changed files and diffs:\n{diffs or '(no file edits)'}\n\n"
            f"Commands/tests run by Implementer:\n{tests or '(none)'}\n\n"
            f"This is review round {round_no} of {task.max_review_rounds or 1}."
        )
        if round_no > 1 and previous_review:
            user += (
                "\n\nPrevious review findings (check whether each one was actually resolved):\n"
                + previous_review[:6000]
            )
        user += "\n\nGive your verdict and at most four short reasons."
        return system, user

    # ----------------------------------------------------------------- runner
    async def _run_task(self, task: TaskRecord) -> None:
        await self._update_task(task, status="planning", phase="planning")
        self._activity("system", "Studio", "phase", "Foreman starts", "Inspecting the project and drafting a plan…", "info")

        sys_p, user_p = self._foreman_prompt(task)
        plan_text = ""
        foreman_ok = False
        try:
            plan_res = await self._agent_loop(
                task, "foreman", "planning", sys_p, user_p, FOREMAN_TOOLS,
                max_steps=max(2, int(self.settings.harness_foreman_steps)),
                max_tokens=1400, temperature=0.2,
                final_instruction="You have reached your inspection step budget. Do not call any tools. "
                "Using what you have already read, return the complete, concrete plan now as plain text.",
            )
            plan_text = plan_res.text
            foreman_ok = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            # Planning is advisory. If the Foreman runs out of road, let the
            # Implementer inspect the workspace directly instead of failing the
            # whole task before any work starts.
            detail = redact(str(exc), self.secrets)[:1200]
            await self._update_agent("foreman", status="error", activity="Plan skipped — Implementer will inspect directly")
            self._activity("foreman", "Foreman", "error", "Foreman could not finish the plan", detail[:600], "warn")
        if not plan_text:
            plan_text = "(Foreman could not finish a plan. Implementer: inspect the workspace yourself, then complete the task.)"
        await self._update_task(task, plan=plan_text, current_agent_id=None)
        if foreman_ok:
            await self._update_agent("foreman", status="done", activity="Plan delivered")
            self._activity("foreman", "Foreman", "plan", "Plan ready", plan_text[:900], "success")

        await self._update_task(task, status="implementing", phase="implementing")
        self._activity("system", "Studio", "phase", "Implementer starts", "Working on the task with read, edit and test tools…", "info")
        sys_i, user_i = self._implementer_prompt(task)
        impl_res = await self._agent_loop(
            task, "implementer", "implementing", sys_i, user_i, IMPLEMENTER_TOOLS,
            max_steps=max(4, self.settings.harness_max_steps), max_tokens=2200, temperature=0.24,
        )
        await self._update_task(task, result=impl_res.text, current_agent_id=None)
        await self._update_agent("implementer", status="done", activity="Implementation finished")
        self._activity(
            "implementer", "Implementer", "done",
            "Implementation finished",
            f"{len(task.changes)} file(s) changed · {len(task.test_outputs)} command(s) — {impl_res.text[:600]}",
            "success",
        )

        if not self.settings.harness_reviewer or not task.changes:
            await self._update_agent("reviewer", status="standby", activity="Not needed (no edits)" if not task.changes else "Disabled")
        else:
            max_rounds = max(1, int(self.settings.harness_review_rounds))
            round_no = 1
            previous_review = ""
            while True:
                await self._update_task(
                    task, status="reviewing", phase="reviewing",
                    review_round=round_no, review="", verdict="",
                )
                self._activity(
                    "system", "Studio", "phase",
                    f"Reviewer starts · round {round_no}/{max_rounds}",
                    "Checking the diff and verification evidence independently…",
                    "info",
                )
                sys_r, user_r = self._reviewer_prompt(task, round_no, previous_review)
                verdict = ""
                review_failed = False
                try:
                    rev_res = await self._agent_loop(
                        task, "reviewer", "reviewing", sys_r, user_r, REVIEWER_TOOLS,
                        max_steps=5, max_tokens=1300, temperature=0.15,
                    )
                    first = rev_res.text.strip().splitlines()[0].upper() if rev_res.text.strip() else ""
                    verdict = "FAIL" if "FAIL" in first else "CONCERNS" if "CONCERN" in first else "PASS"
                    previous_review = rev_res.text
                    task.rounds.append(
                        {
                            "round": round_no,
                            "implementation": impl_res.text,
                            "review": rev_res.text,
                            "verdict": verdict,
                        }
                    )
                    await self._update_task(
                        task, review=rev_res.text, verdict=verdict,
                        rounds=task.rounds, current_agent_id=None,
                    )
                    await self._update_agent("implementer", status="done", activity=f"Round {round_no} implementation")
                    await self._update_agent("reviewer", status="done", activity=f"Verdict: {verdict}")
                    self._activity(
                        "reviewer", "Reviewer", "review",
                        f"Review {round_no}/{max_rounds}: {verdict}",
                        rev_res.text[:900],
                        "success" if verdict == "PASS" else "warn" if verdict == "CONCERNS" else "error",
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    review_failed = True
                    detail = redact(str(exc), self.secrets)[:1200]
                    await self._update_agent("reviewer", status="error", activity="Review failed")
                    self._activity("reviewer", "Reviewer", "error", "Review failed", detail[:600], "warn")
                    await self._update_task(
                        task, current_agent_id=None, verdict="",
                        review=f"Review failed: {detail}",
                    )

                if review_failed or verdict == "PASS" or round_no >= max_rounds:
                    break

                next_round = round_no + 1
                await self._update_task(
                    task, status="remediating", phase="remediating",
                    review_round=next_round, current_agent_id=None,
                )
                self._activity(
                    "system", "Studio", "phase",
                    f"Reviewer requested fixes · {verdict}",
                    f"Revision {next_round} of {max_rounds}. The Implementer is addressing the findings.",
                    "warn",
                )
                sys_i, user_i = self._implementer_prompt(task, next_round, previous_review)
                round_no = next_round
                impl_res = await self._agent_loop(
                    task, "implementer", "remediating", sys_i, user_i, IMPLEMENTER_TOOLS,
                    max_steps=max(4, self.settings.harness_max_steps), max_tokens=2200, temperature=0.24,
                )
                await self._update_task(task, result=impl_res.text, current_agent_id=None)
                await self._update_agent("implementer", status="done", activity=f"Revision {round_no} finished")
                self._activity(
                    "implementer", "Implementer", "done",
                    f"Revision {round_no} finished",
                    f"{len(task.changes)} file(s) changed · {len(task.test_outputs)} command(s) — {impl_res.text[:600]}",
                    "success",
                )

        changes_n = len(task.changes)
        needs_attention = bool(self.settings.harness_reviewer and task.changes and task.verdict != "PASS")
        if needs_attention:
            verdict_label = task.verdict or "REVIEW INCOMPLETE"
            await self._update_task(task, status="needs_attention", current_agent_id=None)
            self._activity(
                "system", "Studio", "done", "Review unresolved · needs attention",
                f"{changes_n} file(s) changed · {verdict_label} after {len(task.rounds)} review round(s)",
                "warn" if task.verdict == "CONCERNS" else "error",
            )
        else:
            await self._update_task(task, status="completed", current_agent_id=None)
            review_note = ""
            if task.verdict:
                review_note = f" · {task.verdict} after {len(task.rounds)} review round(s)"
            self._activity(
                "system", "Studio", "done", "Task complete",
                f"{changes_n} file(s) changed{review_note}",
                "success",
            )

        # A self-restart only happens after a clean finish. The UI (Electron)
        # reacts to this event; the backend stays up until the window reloads.
        restart_ok = task.status == "completed" and task.verdict in {"", "PASS"}
        await self._finish_restart(task, allowed=restart_ok)

    # ---------------------------------------------------------------- streams
    def stream_status(self) -> dict:
        return self.stream.status()

    async def start_stream(self, bounds: dict | None) -> dict:
        return await self.stream.start(bounds)

    async def stop_stream(self) -> dict:
        return await self.stream.stop()

    async def update_stream_bounds(self, bounds: dict) -> dict:
        return await self.stream.update_bounds(bounds)
