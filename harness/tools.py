"""Safe workspace tools exposed to Mox's native coding agents."""
from __future__ import annotations

import asyncio
import difflib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from harness.safety import (
    CheckpointStore,
    CommandDecision,
    Workspace,
    WorkspaceError,
    assess_command,
    redact,
    safe_environment,
)
from voice.config import DATA_DIR, Settings


class ToolArgError(Exception):
    pass


def _schema(name: str, description: str, properties: dict | None = None, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties or {},
                "required": required or [],
                "additionalProperties": False,
            },
        },
    }


_STR = {"type": "string"}
_INT = {"type": "integer"}
_BOOL = {"type": "boolean"}

TOOL_SCHEMAS: dict[str, dict] = {
    "list_dir": _schema(
        "list_dir",
        "List files and folders in a workspace directory. Hidden, dependency and sensitive folders are hidden.",
        {"path": {**_STR, "description": "Directory relative to workspace root. Defaults to '.'."}},
    ),
    "glob": _schema(
        "glob",
        "Find workspace files matching a glob pattern, e.g. '**/*.py' or 'src/**/*.js'.",
        {"pattern": _STR, "path": _STR},
        ["pattern"],
    ),
    "grep": _schema(
        "grep",
        "Search text files in the workspace for a literal string or regular expression.",
        {
            "query": _STR,
            "path": {**_STR, "description": "File or folder relative to workspace. Defaults to '.'."},
            "regex": _BOOL,
            "ignore_case": _BOOL,
            "max_results": _INT,
        },
        ["query"],
    ),
    "read_file": _schema(
        "read_file",
        "Read a text file in the workspace, with 1-based line numbers. Max 400 lines per call.",
        {"path": _STR, "start_line": _INT, "end_line": _INT},
        ["path"],
    ),
    "edit_file": _schema(
        "edit_file",
        "Replace an exact text block in an existing workspace file. Prefer a small unique old_text. "
        "The old_text must match exactly, including whitespace. Fails if not unique unless replace_all is true.",
        {"path": _STR, "old_text": _STR, "new_text": _STR, "replace_all": _BOOL},
        ["path", "old_text", "new_text"],
    ),
    "write_file": _schema(
        "write_file",
        "Create or replace a UTF-8 text file in the workspace. Prefer edit_file for existing files. Parent folders are created.",
        {"path": _STR, "content": _STR},
        ["path", "content"],
    ),
    "run_command": _schema(
        "run_command",
        "Run a PowerShell command in the workspace root. Routine read-only git and test/typecheck commands run automatically. "
        "Destructive, installing, network, deployment or arbitrary commands are sent to the human for approval. "
        "Never try to access files or paths outside the workspace.",
        {"command": _STR, "timeout_s": _INT},
        ["command"],
    ),
    "request_self_restart": _schema(
        "request_self_restart",
        "Ask Mox to restart herself so edits to her own app code take effect. Only works when the workspace is Mox's own project. "
        "Call this after the changes are complete and you have run the relevant tests — the restart happens only after the whole task "
        "finishes and the review passes. Do not call it for edits to unrelated projects.",
        {
            "reason": {**_STR, "description": "Short reason for the restart, e.g. 'updated the Studio restart button'."},
        },
        ["reason"],
    ),
}

READ_ONLY_TOOLS = ("list_dir", "glob", "grep", "read_file")
FOREMAN_TOOLS = READ_ONLY_TOOLS
IMPLEMENTER_TOOLS = ("list_dir", "glob", "grep", "read_file", "edit_file", "write_file", "run_command", "request_self_restart")
REVIEWER_TOOLS = ("list_dir", "glob", "grep", "read_file", "run_command")


def _short_json(obj: Any, limit: int = 400) -> str:
    try:
        text = json.dumps(obj, ensure_ascii=False)
    except Exception:
        text = str(obj)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class ToolRuntime:
    """Executes tool calls for worker agents and enforces workspace boundaries."""

    def __init__(self, runtime: Any, workspace: Workspace, checkpoints: CheckpointStore, settings: Settings) -> None:
        self.runtime = runtime
        self.workspace = workspace
        self.checkpoints = checkpoints
        self.settings = settings
        self.secrets = [settings.llm_api_key, settings.token, settings.twitch_stream_key]
        self._active_processes: set[asyncio.subprocess.Process] = set()

    def schemas(self, names: tuple[str, ...] | list[str]) -> list[dict]:
        return [TOOL_SCHEMAS[n] for n in names if n in TOOL_SCHEMAS]

    def describe_call(self, name: str, args: dict) -> str:
        if name == "read_file":
            return f"read {args.get('path', '?')}"
        if name == "edit_file":
            return f"edit {args.get('path', '?')}"
        if name == "write_file":
            return f"write {args.get('path', '?')}"
        if name == "list_dir":
            return f"list {args.get('path') or '.'}"
        if name == "glob":
            return f"find {args.get('pattern', '?')}"
        if name == "grep":
            return f"search {str(args.get('query', '?'))[:50]!r}"
        if name == "run_command":
            return f"run {redact(str(args.get('command', '')), self.secrets)[:100]}"
        if name == "request_self_restart":
            return f"restart Mox after this task ({str(args.get('reason', ''))[:100]})"
        return name

    async def execute(self, name: str, args: dict, task: Any) -> dict:
        if name not in TOOL_SCHEMAS:
            return {"ok": False, "error": f"unknown tool: {name}"}
        if not isinstance(args, dict):
            return {"ok": False, "error": "tool arguments must be a JSON object"}
        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            return {"ok": False, "error": f"tool not implemented: {name}"}
        start = time.perf_counter()
        try:
            result = await handler(args, task)
        except WorkspaceError as exc:
            result = {"ok": False, "error": str(exc)}
        except ToolArgError as exc:
            result = {"ok": False, "error": str(exc)}
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        if not isinstance(result, dict):
            result = {"ok": True, "result": result}
        text = json.dumps(result, ensure_ascii=False)
        text = redact(text, self.secrets)
        result = json.loads(text)
        result.setdefault("duration_ms", round((time.perf_counter() - start) * 1000, 1))
        return result

    def _rel(self, path: Path) -> str:
        return self.workspace.rel(path)

    def _visible_rel(self, rel: Path) -> bool:
        return all(self.workspace.visible_name(part) for part in rel.parts)

    # ------------------------------------------------------------- read tools
    async def _tool_list_dir(self, args: dict, task: Any) -> dict:
        target = self.workspace.resolve(args.get("path"), allow_root=True)
        if not target.is_dir():
            return {"ok": False, "error": "not a directory"}
        dirs: list[str] = []
        files: list[dict] = []
        omitted = 0
        for entry in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if not self.workspace.visible_name(entry.name):
                omitted += 1
                continue
            if entry.is_dir() and entry.name.lower() in {"node_modules", ".venv", "data", "logs", ".git", ".mox"}:
                omitted += 1
                continue
            if entry.is_symlink():
                omitted += 1
                continue
            if entry.is_dir():
                dirs.append(entry.name + "/")
            elif entry.is_file():
                files.append({"name": entry.name, "bytes": entry.stat().st_size})
        return {
            "ok": True,
            "result": {
                "path": self._rel(target),
                "directories": dirs[:120],
                "files": files[:160],
                "omitted": omitted + max(0, len(dirs) - 120) + max(0, len(files) - 160),
            },
        }

    async def _tool_glob(self, args: dict, task: Any) -> dict:
        pattern = str(args.get("pattern") or "").strip()
        if not pattern:
            raise ToolArgError("pattern is required")
        if Path(pattern).is_absolute() or ".." in Path(pattern).parts:
            raise ToolArgError("pattern must be relative and may not contain '..'")
        base = self.workspace.resolve(args.get("path") or ".", allow_root=True)
        if not base.is_dir():
            raise ToolArgError("glob path must be a directory")
        found: list[str] = []
        try:
            iterator = base.glob(pattern)
        except Exception as exc:  # noqa: BLE001
            raise ToolArgError(f"invalid glob: {exc}") from exc
        for entry in iterator:
            try:
                rel = entry.resolve().relative_to(self.workspace.root)
            except ValueError:
                continue
            if not entry.is_file() or not self._visible_rel(rel):
                continue
            found.append(rel.as_posix())
            if len(found) >= 200:
                break
        return {"ok": True, "result": {"pattern": pattern, "matches": sorted(found), "truncated": len(found) >= 200}}

    async def _tool_grep(self, args: dict, task: Any) -> dict:
        query = str(args.get("query") or "")
        if not query:
            raise ToolArgError("query is required")
        flags = re.I if args.get("ignore_case", True) else 0
        if args.get("regex"):
            try:
                rx = re.compile(query, flags)
            except re.error as exc:
                raise ToolArgError(f"invalid regex: {exc}") from exc
        else:
            rx = re.compile(re.escape(query), flags)
        max_results = max(1, min(int(args.get("max_results") or 40), 100))
        target = self.workspace.resolve(args.get("path") or ".", allow_root=True)
        candidates: list[Path] = []
        if target.is_file():
            candidates = [target]
        elif target.is_dir():
            for current, dirs, names in os.walk(target):
                dirs[:] = [d for d in dirs if self.workspace.visible_name(d)]
                for name in names:
                    if self.workspace.visible_name(name):
                        candidates.append(Path(current) / name)
        else:
            raise ToolArgError("search path does not exist")
        matches: list[dict] = []
        scanned = 0
        for path in candidates:
            if scanned > 2500:
                break
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_500_000:
                continue
            if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz", ".exe", ".dll", ".pt", ".bin", ".onnx"}:
                continue
            try:
                rel = path.resolve().relative_to(self.workspace.root)
                if not self._visible_rel(rel):
                    continue
                data = path.read_bytes()
                if b"\x00" in data[:4096]:
                    continue
                text = data.decode("utf-8", "replace")
            except (OSError, ValueError):
                continue
            scanned += 1
            for number, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    matches.append({"path": rel.as_posix(), "line": number, "text": line.strip()[:400]})
                    if len(matches) >= max_results:
                        return {"ok": True, "result": {"matches": matches, "truncated": True}}
        return {"ok": True, "result": {"matches": matches, "truncated": False}}

    async def _tool_read_file(self, args: dict, task: Any) -> dict:
        path = self.workspace.resolve(args.get("path"))
        if not path.is_file():
            return {"ok": False, "error": "file does not exist"}
        size = path.stat().st_size
        if size > 2_500_000:
            return {"ok": False, "error": "file is too large for read_file; use grep to target it"}
        data = path.read_bytes()
        if b"\x00" in data[:4096]:
            return {"ok": False, "error": "binary file; read_file only handles text"}
        text = data.decode("utf-8", "replace")
        lines = text.splitlines()
        total = len(lines)
        start = max(1, int(args.get("start_line") or 1))
        end_raw = args.get("end_line")
        end = min(total, int(end_raw)) if end_raw is not None else min(total, start + 399)
        if end < start:
            end = start
        shown = min(end, start + 399)  # never send more than 400 lines
        numbered = "\n".join(f"{n:>5}: {lines[n - 1]}" for n in range(start, shown + 1))
        return {
            "ok": True,
            "result": {
                "path": self._rel(path),
                "total_lines": total,
                "start_line": start,
                "end_line": shown,
                "truncated": shown < total,
                "content": numbered,
            },
        }

    # ------------------------------------------------------------ write tools
    def _file_diff(self, rel: str, before: str, after: str) -> str:
        diff = difflib.unified_diff(
            before.splitlines(), after.splitlines(), fromfile=f"a/{rel}", tofile=f"b/{rel}", lineterm=""
        )
        return "\n".join(diff)

    async def _write_checked(self, path: Path, content: str, task: Any) -> None:
        if len(content.encode("utf-8")) > 900_000:
            raise ToolArgError("content is too large (>900 KB); split the file or use a script through an approved command")
        await self.runtime.ensure_task_checkpoint(task, "before file edits")
        rel = self._rel(path)
        if rel.startswith(".mox/") or rel.startswith(".git/"):
            raise WorkspaceError("tool may not edit harness/git internals")
        existed = path.exists()
        before = path.read_text(encoding="utf-8", errors="replace") if existed and path.is_file() else ""
        if existed and not path.is_file():
            raise ToolArgError("target is not a regular file")
        if rel not in task.baselines:
            task.baselines[rel] = before
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="")
        after = path.read_text(encoding="utf-8", errors="replace")
        diff = self._file_diff(rel, task.baselines[rel], after)
        task.changes[rel] = diff
        await self.runtime.on_file_changed(task, rel, diff, existed)

    async def _tool_edit_file(self, args: dict, task: Any) -> dict:
        path = self.workspace.resolve(args.get("path"), for_write=True)
        old = args.get("old_text")
        new = args.get("new_text")
        if not isinstance(old, str) or not old:
            raise ToolArgError("old_text must be a non-empty string")
        if not isinstance(new, str):
            raise ToolArgError("new_text must be a string")
        if not path.is_file():
            return {"ok": False, "error": "file does not exist; use write_file to create it"}
        before = path.read_text(encoding="utf-8", errors="replace")
        count = before.count(old)
        if count == 0:
            return {"ok": False, "error": "old_text was not found exactly; re-read the file and copy the exact block"}
        if count > 1 and not args.get("replace_all", False):
            return {"ok": False, "error": f"old_text occurs {count} times; include more context so it is unique"}
        after = before.replace(old, new) if args.get("replace_all", False) else before.replace(old, new, 1)
        await self._write_checked(path, after, task)
        return {"ok": True, "result": {"path": self._rel(path), "replacements": count if args.get("replace_all") else 1, "diff": task.changes.get(self._rel(path), "")[:4000]}}

    async def _tool_write_file(self, args: dict, task: Any) -> dict:
        path = self.workspace.resolve(args.get("path"), for_write=True)
        content = args.get("content")
        if not isinstance(content, str):
            raise ToolArgError("content must be a string")
        await self._write_checked(path, content, task)
        return {"ok": True, "result": {"path": self._rel(path), "bytes": len(content.encode("utf-8"))}}

    # ------------------------------------------------------ self-maintenance
    def _is_mox_workspace(self) -> bool:
        root = self.workspace.root
        return (root / "voice" / "server.py").is_file() and (root / "electron" / "main.cjs").is_file()

    async def _tool_request_self_restart(self, args: dict, task: Any) -> dict:
        reason = str(args.get("reason") or "").strip()
        if not reason:
            raise ToolArgError("reason is required")
        if not self._is_mox_workspace():
            return {"ok": False, "error": "this workspace is not Mox's own app, so Mox cannot schedule a restart for it"}
        if not getattr(task, "changes", None):
            return {"ok": False, "error": "no files have changed in this task yet; make and verify the edits first"}
        await self.runtime.on_restart_requested(task, reason[:300])
        return {
            "ok": True,
            "result": {
                "scheduled": True,
                "note": "Mox will restart after this task finishes and the review passes. Keep working until your final report.",
            },
        }

    # ------------------------------------------------------------ command tool
    async def _kill_tree(self, proc: asyncio.subprocess.Process) -> None:
        pid = proc.pid
        try:
            if pid:
                killer = await asyncio.create_subprocess_exec(
                    "taskkill.exe", "/PID", str(pid), "/T", "/F",
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                await killer.wait()
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
        try:
            await proc.wait()
        except Exception:  # noqa: BLE001
            pass

    async def _tool_run_command(self, args: dict, task: Any) -> dict:
        command = str(args.get("command") or "").strip()
        if not command:
            raise ToolArgError("command is required")
        decision: CommandDecision = assess_command(command, self.workspace.root)
        if decision.decision == "deny":
            return {"ok": False, "error": f"blocked by safety policy: {decision.reason}", "policy": "deny"}
        if decision.decision == "approval":
            approved = await self.runtime.request_approval(
                task, kind="command", title="Run this command?", detail=redact(command, self.secrets), reason=decision.reason
            )
            if not approved:
                return {"ok": False, "error": "the human declined this command", "policy": "denied_by_human"}
        await self.runtime.ensure_task_checkpoint(task, "before command")
        timeout_s = args.get("timeout_s")
        timeout_s = max(5, min(300, int(timeout_s))) if isinstance(timeout_s, (int, float)) else 120
        env = safe_environment()
        env["MOX_WORKSPACE"] = str(self.workspace.root)
        venv_scripts = self.workspace.root / ".venv" / "Scripts"
        if venv_scripts.is_dir():
            env["PATH"] = str(venv_scripts) + os.pathsep + env.get("PATH", "")
            env["VIRTUAL_ENV"] = str(self.workspace.root / ".venv")
        elif (self.workspace.root / "venv" / "Scripts").is_dir():
            venv_alt = self.workspace.root / "venv" / "Scripts"
            env["PATH"] = str(venv_alt) + os.pathsep + env.get("PATH", "")
            env["VIRTUAL_ENV"] = str(self.workspace.root / "venv")
        temp_dir = DATA_DIR / "tmp"
        temp_dir.mkdir(parents=True, exist_ok=True)
        env["TEMP"] = str(temp_dir)
        env["TMP"] = str(temp_dir)
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        start = time.perf_counter()
        shell = shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"
        proc = await asyncio.create_subprocess_exec(
            shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command,
            cwd=str(self.workspace.root), env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            creationflags=creationflags,
        )
        self._active_processes.add(proc)
        timed_out = False
        raw = b""
        try:
            try:
                raw, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
            except asyncio.TimeoutError:
                timed_out = True
                await self._kill_tree(proc)
            except asyncio.CancelledError:
                await self._kill_tree(proc)
                raise
        finally:
            self._active_processes.discard(proc)
        text = redact((raw or b"").decode("utf-8", "replace"), self.secrets).strip()
        if len(text) > 16000:
            text = text[:8000] + "\n… [middle omitted] …\n" + text[-8000:]
        elapsed = round((time.perf_counter() - start) * 1000, 1)
        if timed_out:
            return {"ok": False, "error": f"command timed out after {timeout_s}s", "timed_out": True, "output": text, "duration_ms": elapsed}
        code = proc.returncode if proc.returncode is not None else -1
        return {"ok": True, "result": {"exit_code": code, "output": text, "timed_out": False, "duration_ms": elapsed, "success": code == 0}}
