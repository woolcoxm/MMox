import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.safety import CheckpointStore, Workspace
from harness.tools import ToolRuntime
from voice.config import Settings


class FakeRuntime:
    def __init__(self, workspace, allow=False):
        self.workspace = workspace
        self.allow = allow
        self.approvals = []
        self.checkpoints = []
        self.changes = []
        self.restarts = []

    async def ensure_task_checkpoint(self, task, label):
        if task.checkpoints:
            return
        task.checkpoints.append({"id": "cp-test", "files": 1})

    async def on_file_changed(self, task, rel, diff, existed):
        self.changes.append((rel, diff, existed))

    async def request_approval(self, task, kind, title, detail, reason):
        self.approvals.append({"kind": kind, "title": title, "detail": detail, "reason": reason})
        return self.allow

    async def on_restart_requested(self, task, reason):
        self.restarts.append(reason)


def make_runtime(tmp_path, allow=False):
    (tmp_path / "README.md").write_text("# Demo\nhello world\n", encoding="utf-8")
    settings = replace(Settings.from_env(), workspace_root=str(tmp_path), harness_reviewer=False, harness_max_steps=4)
    workspace = Workspace(tmp_path)
    fake = FakeRuntime(workspace, allow=allow)
    tools = ToolRuntime(fake, workspace, CheckpointStore(workspace), settings)
    task = SimpleNamespace(id="task-test", changes={}, baselines={}, checkpoints=[], test_outputs=[])
    return tools, task, fake


@pytest.mark.asyncio
async def test_file_tools_read_edit_write_and_record_diff(tmp_path):
    tools, task, fake = make_runtime(tmp_path)
    listed = await tools.execute("list_dir", {}, task)
    assert listed["ok"] and "README.md" in [f["name"] for f in listed["result"]["files"]]
    read = await tools.execute("read_file", {"path": "README.md"}, task)
    assert read["ok"] and "hello world" in read["result"]["content"]
    grep = await tools.execute("grep", {"query": "hello"}, task)
    assert grep["ok"] and grep["result"]["matches"][0]["line"] == 2
    edit = await tools.execute("edit_file", {"path": "README.md", "old_text": "hello world", "new_text": "hello Mox"}, task)
    assert edit["ok"] and edit["result"]["replacements"] == 1
    assert "hello Mox" in (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "-hello world" in task.changes["README.md"] and "+hello Mox" in task.changes["README.md"]
    write = await tools.execute("write_file", {"path": "docs/new.md", "content": "# New\n"}, task)
    assert write["ok"] and (tmp_path / "docs" / "new.md").read_text(encoding="utf-8") == "# New\n"
    assert task.checkpoints
    assert any(c[0] == "README.md" for c in fake.changes)


@pytest.mark.asyncio
async def test_request_self_restart_requires_mox_workspace_and_changes(tmp_path):
    tools, task, fake = make_runtime(tmp_path)
    task.changes["README.md"] = "diff"
    out = await tools.execute("request_self_restart", {"reason": "test change"}, task)
    assert not out["ok"] and "not Mox's own app" in out["error"]
    assert fake.restarts == []

    (tmp_path / "voice").mkdir()
    (tmp_path / "voice" / "server.py").write_text("print('mox')\n", encoding="utf-8")
    (tmp_path / "electron").mkdir()
    (tmp_path / "electron" / "main.cjs").write_text("// mox shell\n", encoding="utf-8")

    task.changes.clear()
    out = await tools.execute("request_self_restart", {"reason": "test change"}, task)
    assert not out["ok"] and "no files have changed" in out["error"]
    assert fake.restarts == []

    task.changes["README.md"] = "diff"
    out = await tools.execute("request_self_restart", {"reason": "test change"}, task)
    assert out["ok"] and out["result"]["scheduled"] is True
    assert fake.restarts == ["test change"]


@pytest.mark.asyncio
async def test_file_tools_refuse_secrets_and_escape(tmp_path):
    (tmp_path / ".env.local").write_text("KEY=secret", encoding="utf-8")
    tools, task, fake = make_runtime(tmp_path)
    for args in ({"path": "../outside"}, {"path": ".env.local"}, {"path": "C:/Windows/win.ini"}, {"path": ".venv/x"}):
        out = await tools.execute("read_file", args, task)
        assert not out["ok"]
    out = await tools.execute("write_file", {"path": "../escape.py", "content": "bad"}, task)
    assert not out["ok"]
    assert not (tmp_path.parent / "escape.py").exists()


@pytest.mark.asyncio
async def test_edit_file_requires_exact_unique_match(tmp_path):
    (tmp_path / "a.txt").write_text("one two one", encoding="utf-8")
    tools, task, fake = make_runtime(tmp_path)
    out = await tools.execute("edit_file", {"path": "a.txt", "old_text": "one", "new_text": "X"}, task)
    assert not out["ok"] and "occurs" in out["error"]
    out = await tools.execute("edit_file", {"path": "a.txt", "old_text": "missing", "new_text": "X"}, task)
    assert not out["ok"]
    out = await tools.execute("edit_file", {"path": "a.txt", "old_text": "one", "new_text": "X", "replace_all": True}, task)
    assert out["ok"] and (tmp_path / "a.txt").read_text(encoding="utf-8") == "X two X"


@pytest.mark.asyncio
async def test_command_requires_approval_and_denial_does_not_execute(tmp_path):
    tools, task, fake = make_runtime(tmp_path, allow=False)
    out = await tools.execute("run_command", {"command": "Write-Output hello-from-mox"}, task)
    assert not out["ok"] and "declined" in out["error"]
    assert fake.approvals and fake.approvals[0]["kind"] == "command"


@pytest.mark.asyncio
async def test_system_destructive_command_never_runs_even_if_would_approve(tmp_path):
    tools, task, fake = make_runtime(tmp_path, allow=True)
    out = await tools.execute("run_command", {"command": "Format-Volume -DriveLetter C"}, task)
    assert not out["ok"] and "blocked by safety policy" in out["error"]
    assert not fake.approvals


@pytest.mark.asyncio
async def test_approved_command_runs_with_redacted_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-very-secret-value-123456789")
    tools, task, fake = make_runtime(tmp_path, allow=True)
    out = await tools.execute("run_command", {"command": "Write-Output hello-mox"}, task)
    assert out["ok"] and out["result"]["exit_code"] == 0
    assert "hello-mox" in out["result"]["output"]
    out2 = await tools.execute("run_command", {"command": "Write-Output $env:LLM_API_KEY"}, task)
    # The approved test command sees no app credentials in its environment.
    assert out2["ok"]
    assert "sk-very-secret-value" not in out2["result"]["output"]


@pytest.mark.asyncio
async def test_auto_allowed_git_status_runs_without_approval(tmp_path):
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    import subprocess
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    tools, task, fake = make_runtime(tmp_path, allow=False)
    out = await tools.execute("run_command", {"command": "git status --short"}, task)
    assert out["ok"] and out["result"]["exit_code"] == 0
    assert not fake.approvals
