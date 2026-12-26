import os
from pathlib import Path

from harness.safety import CheckpointStore, Workspace, WorkspaceError, assess_command, safe_environment


def test_workspace_blocks_escape_secret_and_protected_paths(tmp_path):
    (tmp_path / ".env.local").write_text("SECRET=1", encoding="utf-8")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "x.txt").write_text("x", encoding="utf-8")
    w = Workspace(tmp_path)
    for bad in ("../outside", "C:/Windows/win.ini", ".env.local", ".env", "data/x.txt", ".mox/x", "node_modules/x"):
        try:
            w.resolve(bad)
            assert False, f"{bad} should have been blocked"
        except WorkspaceError:
            pass
    (tmp_path / "ok.py").write_text("x = 1", encoding="utf-8")
    assert w.resolve("ok.py").name == "ok.py"


def test_subprocess_env_strips_app_secrets(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-secret")
    monkeypatch.setenv("VOICE_ROOM_TOKEN", "tok")
    monkeypatch.setenv("TWITCH_STREAM_KEY", "live_key")
    monkeypatch.setenv("MOX_TEST_SAFE", "keep")
    env = safe_environment()
    assert "LLM_API_KEY" not in env
    assert "VOICE_ROOM_TOKEN" not in env
    assert "TWITCH_STREAM_KEY" not in env
    assert env["MOX_TEST_SAFE"] == "keep"


def test_command_policy_allows_plain_tests_and_blocks_system_destruction(tmp_path):
    root = str(tmp_path)
    (tmp_path / "examples" / "smoke").mkdir(parents=True)
    assert assess_command("git status --short", root).decision == "allow"
    assert assess_command(r".venv\Scripts\python.exe -m pytest voice/tests -q", root).decision == "allow"
    assert assess_command("pnpm test:python", root).decision == "allow"
    assert assess_command("Format-Volume -DriveLetter C", root).decision == "deny"
    assert assess_command("Remove-Item C:\\ -Recurse -Force", root).decision == "deny"
    assert assess_command("reg add HKLM\\Software\\x /v a /d b", root).decision == "deny"
    assert assess_command("npm install left-pad", root).decision == "approval"
    assert assess_command("git push origin main", root).decision == "approval"
    assert assess_command("pytest $(Remove-Item x)", root).decision == "approval" or assess_command("pytest $(Remove-Item x)", root).decision == "deny"
    assert assess_command(f"Get-Content {tmp_path.parent / 'outside.txt'}", root).decision == "deny"
    assert assess_command("python -c \"print(1)\"", root).decision == "approval"
    assert assess_command("cd examples/smoke && python -m pytest -v", root).decision == "allow"
    assert assess_command("Set-Location examples\\smoke; pytest -q", root).decision == "allow"
    assert assess_command("cd examples/smoke && Remove-Item -Recurse .", root).decision == "approval"
    assert assess_command("cd .. && pytest -q", root).decision == "deny"
    assert assess_command("cd examples/smoke && python -m pytest -v; npm install left-pad", root).decision == "approval"


def test_checkpoint_copies_source_but_not_secrets_or_dependencies(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('hi')", encoding="utf-8")
    (tmp_path / ".env.local").write_text("LLM_API_KEY=secret", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text("x", encoding="utf-8")
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    w = Workspace(tmp_path)
    cs = CheckpointStore(w)
    info = cs.create("task-001", "test")
    files = sorted(p.relative_to(tmp_path).as_posix() for p in (tmp_path / info["path"]).rglob("*") if p.is_file())
    assert any(f.endswith("src/app.py") for f in files)
    assert any(f.endswith("package.json") for f in files)
    assert not any(f.endswith(".env.local") for f in files)
    assert not any("node_modules" in f for f in files)
    assert any(f.endswith("manifest.json") for f in files)
