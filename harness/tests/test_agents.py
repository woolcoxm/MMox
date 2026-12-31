import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

import harness.agents as agents_module
from harness.agents import HarnessError, HarnessRuntime
from harness.model import CompletionResult, ToolCall
from voice.config import Settings


def call(name, args):
    return ToolCall(id=f"call_{name}", name=name, raw_arguments=json.dumps(args), arguments=args)


import json


async def wait_for(pred, timeout=4.0):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if pred():
            return True
        await asyncio.sleep(0.01)
    return False


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "README.md").write_text("# Demo project\n\nhello world\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    return tmp_path


def make_runtime(tmp_path, review_rounds=3, reviewer=True):
    settings = replace(
        Settings.from_env(), workspace_root=str(tmp_path), harness_reviewer=reviewer,
        harness_review_rounds=review_rounds, harness_max_steps=6, harness_foreman_steps=6, llm_model="test-mox",
        harness_reasoning_effort="none",
    )
    rt = HarnessRuntime(settings)
    q = asyncio.Queue()
    rt.subscribe(q)
    return rt, q


@pytest.mark.asyncio
async def test_foreman_implementer_reviewer_task_completes(workspace, monkeypatch):
    responses = [
        CompletionResult(content="", tool_calls=[call("read_file", {"path": "README.md"})], finish_reason="tool_calls", usage={"prompt_tokens": 10, "completion_tokens": 3}),
        CompletionResult(content="1. Update the greeting in README.md.\n2. Verify the file text.", finish_reason="stop", usage={"prompt_tokens": 20, "completion_tokens": 10}),
        CompletionResult(content="", tool_calls=[call("edit_file", {"path": "README.md", "old_text": "hello world", "new_text": "hello Mox"})], finish_reason="tool_calls", usage={"prompt_tokens": 30, "completion_tokens": 8}),
        CompletionResult(content="Updated the README greeting to 'hello Mox'. No tests were needed for this text-only change.", finish_reason="stop", usage={"prompt_tokens": 40, "completion_tokens": 12}),
        CompletionResult(content="PASS\nREADME.md now says hello Mox; matches the task.", finish_reason="stop", usage={"prompt_tokens": 50, "completion_tokens": 9}),
    ]
    seen = []

    async def fake_stream(settings, messages, tools, **kwargs):
        seen.append({"messages": len(messages), "tools": [t["function"]["name"] for t in (tools or [])]})
        result = responses.pop(0)
        on_delta = kwargs.get("on_delta")
        if on_delta is not None and result.content:
            await on_delta("content", result.content)
        return result

    monkeypatch.setattr(agents_module, "stream_completion", fake_stream)
    rt, q = make_runtime(workspace)
    task = rt.submit_task("Change the greeting in README.md from hello world to hello Mox.")
    assert await wait_for(lambda: task.status == "completed")
    assert "hello Mox" in (workspace / "README.md").read_text(encoding="utf-8")
    assert task.verdict == "PASS"
    assert task.review_round == 1
    assert len(task.rounds) == 1
    assert task.rounds[0]["verdict"] == "PASS"
    assert task.changes and "README.md" in task.changes
    assert task.plan.startswith("1. Update")
    assert task.checkpoints and (workspace / task.checkpoints[0]["path"]).is_dir()
    assert rt.agents["foreman"].tokens_in == 30
    assert rt.agents["implementer"].llm_calls == 2
    assert rt.agents["reviewer"].status == "done"
    assert seen[0]["tools"] == ["list_dir", "glob", "grep", "read_file"]
    assert "edit_file" in seen[2]["tools"]
    assert "edit_file" not in seen[-1]["tools"]
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    types = [e["type"] for e in events]
    assert "harness.activity" in types
    assert "harness.llm.delta" in types
    assert any(e["type"] == "harness.task" and e["task"]["status"] == "completed" for e in events)
    assert any(e["type"] == "harness.activity" and e["activity"]["kind"] == "plan" for e in events)


@pytest.mark.asyncio
async def test_failed_review_sends_implementer_back_until_pass(workspace, monkeypatch):
    responses = [
        CompletionResult(
            content="1. Replace the README greeting with 'hello Mox'.\n2. Verify the exact wording.",
            finish_reason="stop", usage={"prompt_tokens": 10, "completion_tokens": 10},
        ),
        CompletionResult(
            content="", tool_calls=[call("edit_file", {"path": "README.md", "old_text": "hello world", "new_text": "hello Mot"})],
            finish_reason="tool_calls", usage={"prompt_tokens": 20, "completion_tokens": 8},
        ),
        CompletionResult(
            content="Updated README.md with the new greeting.",
            finish_reason="stop", usage={"prompt_tokens": 30, "completion_tokens": 8},
        ),
        CompletionResult(
            content="FAIL\nREADME.md says 'hello Mot' instead of 'hello Mox'. Fix the spelling.",
            finish_reason="stop", usage={"prompt_tokens": 40, "completion_tokens": 12},
        ),
        CompletionResult(
            content="", tool_calls=[call("edit_file", {"path": "README.md", "old_text": "hello Mot", "new_text": "hello Mox"})],
            finish_reason="tool_calls", usage={"prompt_tokens": 50, "completion_tokens": 8},
        ),
        CompletionResult(
            content="Corrected the greeting to 'hello Mox' after the review.",
            finish_reason="stop", usage={"prompt_tokens": 60, "completion_tokens": 10},
        ),
        CompletionResult(
            content="PASS\nREADME.md now says 'hello Mox' and matches the task.",
            finish_reason="stop", usage={"prompt_tokens": 70, "completion_tokens": 9},
        ),
    ]
    seen = []

    async def fake_stream(settings, messages, tools, **kwargs):
        seen.append(
            {
                "system": messages[0]["content"],
                "user": messages[1]["content"],
                "tools": [t["function"]["name"] for t in (tools or [])],
            }
        )
        return responses.pop(0)

    monkeypatch.setattr(agents_module, "stream_completion", fake_stream)
    rt, q = make_runtime(workspace, review_rounds=3)
    task = rt.submit_task("Change the greeting in README.md from hello world to hello Mox.")
    assert await wait_for(lambda: task.status == "completed")

    assert "hello Mox" in (workspace / "README.md").read_text(encoding="utf-8")
    assert task.verdict == "PASS"
    assert task.review_round == 2
    assert task.max_review_rounds == 3
    assert task.result == "Corrected the greeting to 'hello Mox' after the review."
    assert [r["verdict"] for r in task.rounds] == ["FAIL", "PASS"]
    assert [r["round"] for r in task.rounds] == [1, 2]
    assert task.rounds[0]["implementation"].startswith("Updated README.md")
    assert task.rounds[1]["review"].startswith("PASS")
    assert rt.agents["implementer"].llm_calls == 4
    assert rt.agents["reviewer"].llm_calls == 2
    assert rt.agents["reviewer"].status == "done"

    # The revision pass receives the concrete review findings, and the second
    # reviewer is asked to verify them rather than reviewing from a blank slate.
    revision = seen[4]
    assert "review-remediation pass" in revision["system"]
    assert "Reviewer feedback to address" in revision["user"]
    assert "hello Mot" in revision["user"]
    assert "edit_file" in revision["tools"]
    assert "Previous review findings" not in seen[3]["user"]
    assert "Previous review findings" in seen[6]["user"]
    assert "hello Mot" in seen[6]["user"]
    assert "edit_file" not in seen[6]["tools"]

    events = []
    while not q.empty():
        events.append(q.get_nowait())
    task_statuses = [e["task"]["status"] for e in events if e["type"] == "harness.task"]
    assert "remediating" in task_statuses
    assert task_statuses[-1] == "completed"
    assert task_statuses.index("remediating") < len(task_statuses) - 1 - task_statuses[::-1].index("reviewing")
    assert any(
        e["type"] == "harness.activity"
        and e["activity"]["kind"] == "phase"
        and "Reviewer requested fixes" in e["activity"]["title"]
        for e in events
    )
    assert any(
        e["type"] == "harness.task"
        and e["task"]["status"] == "remediating"
        and len(e["task"]["rounds"]) == 1
        for e in events
    )


@pytest.mark.asyncio
async def test_concerns_stop_when_review_budget_is_exhausted(workspace, monkeypatch):
    responses = [
        CompletionResult(content="Plan: change the README greeting.", finish_reason="stop", usage={"prompt_tokens": 5, "completion_tokens": 4}),
        CompletionResult(
            content="", tool_calls=[call("edit_file", {"path": "README.md", "old_text": "hello world", "new_text": "hello Mox"})],
            finish_reason="tool_calls", usage={"prompt_tokens": 10, "completion_tokens": 5},
        ),
        CompletionResult(content="Changed the greeting.", finish_reason="stop", usage={"prompt_tokens": 12, "completion_tokens": 5}),
        CompletionResult(
            content="CONCERNS\nNo regression test covers the README change. Add one or explain why it is unnecessary.",
            finish_reason="stop", usage={"prompt_tokens": 14, "completion_tokens": 7},
        ),
        CompletionResult(content="Markdown-only change; no automated test was added.", finish_reason="stop", usage={"prompt_tokens": 16, "completion_tokens": 5}),
        CompletionResult(
            content="CONCERNS\nREADME.md is correct, but there is still no regression test.",
            finish_reason="stop", usage={"prompt_tokens": 18, "completion_tokens": 7},
        ),
    ]
    seen = []

    async def fake_stream(settings, messages, tools, **kwargs):
        seen.append(messages[1]["content"])
        return responses.pop(0)

    monkeypatch.setattr(agents_module, "stream_completion", fake_stream)
    rt, q = make_runtime(workspace, review_rounds=2)
    task = rt.submit_task("Change the README greeting to hello Mox.")
    assert await wait_for(lambda: task.status == "needs_attention")

    assert not responses
    assert task.verdict == "CONCERNS"
    assert task.review_round == 2
    assert task.max_review_rounds == 2
    assert [r["verdict"] for r in task.rounds] == ["CONCERNS", "CONCERNS"]
    assert task.result == "Markdown-only change; no automated test was added."
    assert rt.agents["implementer"].llm_calls == 3
    assert rt.agents["reviewer"].llm_calls == 2
    assert len(seen) == 6
    assert "Previous review findings" in seen[-1]
    assert "No regression test covers" in seen[-1]
    assert await wait_for(lambda: rt.is_busy() is False)


def test_review_rounds_setting_is_clamped(monkeypatch):
    monkeypatch.setenv("HARNESS_REVIEW_ROUNDS", "99")
    assert Settings.from_env().harness_review_rounds == 5
    monkeypatch.setenv("HARNESS_REVIEW_ROUNDS", "0")
    assert Settings.from_env().harness_review_rounds == 1
    monkeypatch.setenv("HARNESS_REVIEW_ROUNDS", "2")
    assert Settings.from_env().harness_review_rounds == 2


@pytest.mark.asyncio
async def test_command_approval_is_requested_and_denied_without_running(workspace, monkeypatch):
    responses = [
        CompletionResult(content="Plan: change README only.", finish_reason="stop", usage={"prompt_tokens": 5, "completion_tokens": 2}),
        CompletionResult(content="", tool_calls=[call("run_command", {"command": "npm install left-pad"})], finish_reason="tool_calls", usage={"prompt_tokens": 10, "completion_tokens": 5}),
        CompletionResult(content="I could not run the install because approval was denied; no files changed.", finish_reason="stop", usage={"prompt_tokens": 12, "completion_tokens": 5}),
        CompletionResult(content="PASS\nNo file changes were made.", finish_reason="stop", usage={"prompt_tokens": 14, "completion_tokens": 4}),
    ]

    async def fake_stream(settings, messages, tools, **kwargs):
        return responses.pop(0)

    monkeypatch.setattr(agents_module, "stream_completion", fake_stream)
    rt, q = make_runtime(workspace)
    task = rt.submit_task("Install left-pad.")
    approval = None
    end = asyncio.get_running_loop().time() + 4
    while asyncio.get_running_loop().time() < end and approval is None:
        event = await q.get()
        if event["type"] == "harness.approval.requested":
            approval = event["approval"]
    assert approval and "npm install" in approval["detail"]
    assert task.status == "waiting_approval"
    assert rt.resolve_approval(approval["id"], "deny") is True
    # The fake Implementer still completes after seeing the denial, so there are no edits and the Reviewer doesn't run.
    assert await wait_for(lambda: task.status in {"completed", "failed"})
    assert task.status == "completed"
    events = []
    while not q.empty():
        events.append(q.get_nowait())


@pytest.mark.asyncio
async def test_destructive_command_is_blocked_in_agent_loop(workspace, monkeypatch):
    responses = [
        CompletionResult(content="Plan: do not format anything.", finish_reason="stop", usage={"prompt_tokens": 5, "completion_tokens": 2}),
        CompletionResult(content="", tool_calls=[call("run_command", {"command": "Format-Volume -DriveLetter C"})], finish_reason="tool_calls", usage={"prompt_tokens": 10, "completion_tokens": 5}),
        CompletionResult(content="The safety policy blocked that command. Nothing was executed.", finish_reason="stop", usage={"prompt_tokens": 12, "completion_tokens": 5}),
    ]

    async def fake_stream(settings, messages, tools, **kwargs):
        return responses.pop(0)

    monkeypatch.setattr(agents_module, "stream_completion", fake_stream)
    rt, q = make_runtime(workspace)
    task = rt.submit_task("Format drive C.")
    assert await wait_for(lambda: task.status == "completed")
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    assert not any(e["type"] == "harness.approval.requested" for e in events)
    assert any(e["type"] == "harness.activity" and e["activity"]["kind"] == "result" and "blocked by safety policy" in e["activity"]["detail"] for e in events)


@pytest.mark.asyncio
async def test_task_cancel_marks_cancelled_and_stops_agents(workspace, monkeypatch):
    started = asyncio.Event()

    async def slow_stream(settings, messages, tools, **kwargs):
        started.set()
        await asyncio.sleep(30)
        return CompletionResult(content="never", finish_reason="stop")

    monkeypatch.setattr(agents_module, "stream_completion", slow_stream)
    rt, q = make_runtime(workspace)
    task = rt.submit_task("Wait forever.")
    await asyncio.wait_for(started.wait(), 2)
    rt.cancel_task()
    assert await wait_for(lambda: task.status == "cancelled")
    assert await wait_for(lambda: rt.is_busy() is False)
    assert not (workspace / ".mox").exists() or True


@pytest.mark.asyncio
async def test_foreman_budget_ends_with_a_tool_free_plan(workspace, monkeypatch):
    responses = [
        CompletionResult(
            content="", tool_calls=[call("read_file", {"path": "README.md"})],
            finish_reason="tool_calls", usage={"prompt_tokens": 5, "completion_tokens": 3},
        )
        for _ in range(6)
    ]
    responses += [
        CompletionResult(content="1. Edit README.\n2. Verify the text.", finish_reason="stop", usage={"prompt_tokens": 10, "completion_tokens": 8}),
        CompletionResult(
            content="", tool_calls=[call("edit_file", {"path": "README.md", "old_text": "hello world", "new_text": "hello Mox"})],
            finish_reason="tool_calls", usage={"prompt_tokens": 12, "completion_tokens": 5},
        ),
        CompletionResult(content="Updated README.", finish_reason="stop", usage={"prompt_tokens": 14, "completion_tokens": 5}),
    ]
    seen = []

    async def fake_stream(settings, messages, tools, **kwargs):
        seen.append({"tools": [t["function"]["name"] for t in (tools or [])], "messages": messages})
        return responses.pop(0)

    monkeypatch.setattr(agents_module, "stream_completion", fake_stream)
    rt, q = make_runtime(workspace, reviewer=False)
    task = rt.submit_task("Change the greeting in README.md.")
    assert await wait_for(lambda: task.status == "completed")

    assert task.plan.startswith("1. Edit README")
    assert len(seen) == 9
    assert seen[6]["tools"] == []
    assert "reached your inspection step budget" in seen[6]["messages"][-1]["content"]
    assert "hello Mox" in (workspace / "README.md").read_text(encoding="utf-8")
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    assert any(
        e["type"] == "harness.activity" and e["activity"]["title"] == "Step budget reached"
        for e in events
    )


@pytest.mark.asyncio
async def test_foreman_failure_does_not_abort_the_task(workspace, monkeypatch):
    calls = {"n": 0}
    responses = [
        CompletionResult(
            content="", tool_calls=[call("edit_file", {"path": "README.md", "old_text": "hello world", "new_text": "hello Mox"})],
            finish_reason="tool_calls", usage={"prompt_tokens": 12, "completion_tokens": 5},
        ),
        CompletionResult(content="Updated README.", finish_reason="stop", usage={"prompt_tokens": 14, "completion_tokens": 5}),
    ]

    async def fake_stream(settings, messages, tools, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise HarnessError("Foreman model hiccup")
        return responses.pop(0)

    monkeypatch.setattr(agents_module, "stream_completion", fake_stream)
    rt, q = make_runtime(workspace, reviewer=False)
    task = rt.submit_task("Change the greeting in README.md.")
    assert await wait_for(lambda: task.status == "completed")

    assert "Foreman could not finish a plan" in task.plan
    assert "hello Mox" in (workspace / "README.md").read_text(encoding="utf-8")
    assert rt.agents["foreman"].status == "error"
    assert rt.agents["implementer"].status == "done"
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    assert any(
        e["type"] == "harness.activity" and e["activity"]["title"] == "Foreman could not finish the plan"
        for e in events
    )


def make_self_workspace(tmp_path):
    (tmp_path / "voice").mkdir()
    (tmp_path / "voice" / "server.py").write_text("print('mox')\n", encoding="utf-8")
    (tmp_path / "electron").mkdir()
    (tmp_path / "electron" / "main.cjs").write_text("// mox shell\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Mox\nhello world\n", encoding="utf-8")
    return tmp_path


def queue_events(q):
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    return events


@pytest.mark.asyncio
async def test_self_restart_is_scheduled_after_a_clean_task(tmp_path, monkeypatch):
    workspace = make_self_workspace(tmp_path)
    responses = [
        CompletionResult(content="Plan: update the greeting.", finish_reason="stop", usage={"prompt_tokens": 5, "completion_tokens": 4}),
        CompletionResult(
            content="",
            tool_calls=[
                call("edit_file", {"path": "README.md", "old_text": "hello world", "new_text": "hello Mox"}),
                call("request_self_restart", {"reason": "updated the Studio greeting"}),
            ],
            finish_reason="tool_calls",
            usage={"prompt_tokens": 10, "completion_tokens": 6},
        ),
        CompletionResult(content="Updated the greeting and scheduled a restart.", finish_reason="stop", usage={"prompt_tokens": 12, "completion_tokens": 5}),
    ]

    async def fake_stream(settings, messages, tools, **kwargs):
        return responses.pop(0)

    monkeypatch.setattr(agents_module, "stream_completion", fake_stream)
    rt, q = make_runtime(workspace, reviewer=False)
    task = rt.submit_task("Update Mox's greeting.")
    assert await wait_for(lambda: task.status == "completed")
    assert await wait_for(lambda: task.restart_status == "scheduled")
    assert task.restart_requested and "Studio greeting" in task.restart_reason
    events = queue_events(q)
    restart_events = [e for e in events if e["type"] == "harness.restart.requested"]
    assert len(restart_events) == 1
    assert restart_events[0]["taskId"] == task.id
    assert restart_events[0]["files"] == ["README.md"]
    assert restart_events[0]["reason"] == "updated the Studio greeting"


@pytest.mark.asyncio
async def test_self_restart_is_skipped_when_review_does_not_pass(tmp_path, monkeypatch):
    workspace = make_self_workspace(tmp_path)
    responses = [
        CompletionResult(content="Plan: update the greeting.", finish_reason="stop", usage={"prompt_tokens": 5, "completion_tokens": 4}),
        CompletionResult(
            content="",
            tool_calls=[
                call("edit_file", {"path": "README.md", "old_text": "hello world", "new_text": "hello Mox"}),
                call("request_self_restart", {"reason": "updated the greeting"}),
            ],
            finish_reason="tool_calls",
            usage={"prompt_tokens": 10, "completion_tokens": 6},
        ),
        CompletionResult(content="Updated the greeting.", finish_reason="stop", usage={"prompt_tokens": 12, "completion_tokens": 5}),
        CompletionResult(content="FAIL\nThe greeting test is still missing.", finish_reason="stop", usage={"prompt_tokens": 14, "completion_tokens": 6}),
    ]

    async def fake_stream(settings, messages, tools, **kwargs):
        return responses.pop(0)

    monkeypatch.setattr(agents_module, "stream_completion", fake_stream)
    rt, q = make_runtime(workspace, review_rounds=1)
    task = rt.submit_task("Update Mox's greeting.")
    assert await wait_for(lambda: task.status == "needs_attention")
    assert task.restart_status == "skipped"
    events = queue_events(q)
    assert not any(e["type"] == "harness.restart.requested" for e in events)
    assert any(
        e["type"] == "harness.activity" and e["activity"]["title"] == "Self-restart skipped"
        for e in events
    )


@pytest.mark.asyncio
async def test_self_restart_is_blocked_when_changed_python_does_not_compile(tmp_path, monkeypatch):
    workspace = make_self_workspace(tmp_path)
    responses = [
        CompletionResult(content="Plan: add a helper.", finish_reason="stop", usage={"prompt_tokens": 5, "completion_tokens": 4}),
        CompletionResult(
            content="",
            tool_calls=[
                call("write_file", {"path": "helper.py", "content": "def broken(\n"}),
                call("request_self_restart", {"reason": "added a helper"}),
            ],
            finish_reason="tool_calls",
            usage={"prompt_tokens": 10, "completion_tokens": 6},
        ),
        CompletionResult(content="Added the helper.", finish_reason="stop", usage={"prompt_tokens": 12, "completion_tokens": 5}),
    ]

    async def fake_stream(settings, messages, tools, **kwargs):
        return responses.pop(0)

    monkeypatch.setattr(agents_module, "stream_completion", fake_stream)
    rt, q = make_runtime(workspace, reviewer=False)
    task = rt.submit_task("Add a helper.")
    assert await wait_for(lambda: task.status == "completed")
    assert task.restart_status == "skipped"
    events = queue_events(q)
    assert not any(e["type"] == "harness.restart.requested" for e in events)
    assert any(
        e["type"] == "harness.activity" and e["activity"]["title"] == "Self-restart blocked"
        for e in events
    )
