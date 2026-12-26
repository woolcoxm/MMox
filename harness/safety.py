"""Workspace boundaries, secret hygiene, checkpoints and command policy."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


class WorkspaceError(Exception):
    """The requested path is outside the workspace or is sensitive."""


EXCLUDED_DIRS = {
    ".git", ".mox", "node_modules", ".venv", "data", "logs", "dist", "test-results",
    "__pycache__", ".pytest_cache", "tmp", ".next", "build", "coverage",
}

SENSITIVE_NAMES = {
    ".npmrc", ".netrc", ".pypirc", "credentials", "credentials.json", "secrets.json",
    "secrets.yaml", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", ".git-credentials",
}
SENSITIVE_SUFFIXES = {".pem", ".key", ".pfx", ".p12", ".kdbx", ".ppk"}
SENSITIVE_PARTS = {".ssh", ".aws", ".gnupg", ".azure"}

_SECRET_VALUE_RE = re.compile(r"(?i)(sk-[a-z0-9_\-]{16,}|ghp_[a-z0-9]{20,}|github_pat_[a-z0-9_]{20,})")
_SHELL_CONTROL_RE = re.compile(r"[;&|`<>\r\n]")


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    out = str(text)
    for secret in secrets:
        if secret and len(secret) >= 6:
            out = out.replace(secret, "[REDACTED]")
    return _SECRET_VALUE_RE.sub("[REDACTED]", out)


def safe_environment(base: dict[str, str] | None = None) -> dict[str, str]:
    """Subprocess environment without the app's credentials or unrelated secrets."""
    source = dict(os.environ if base is None else base)
    blocked = re.compile(r"(?i)(key|token|secret|password|credential|cookie|auth)")
    env: dict[str, str] = {}
    for key, value in source.items():
        if blocked.search(key):
            continue
        env[key] = value
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["NO_COLOR"] = "1"
    return env


class Workspace:
    """Resolves all worker paths inside one project and refuses secret material."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise WorkspaceError(f"workspace does not exist: {self.root}")

    def resolve(self, raw_path: str | None, *, allow_root: bool = False, for_write: bool = False) -> Path:
        raw = str(raw_path if raw_path not in (None, "") else ".")
        raw = raw.strip().replace("\\", "/")
        if "\x00" in raw:
            raise WorkspaceError("invalid path")
        p = Path(raw)
        if p.is_absolute():
            raise WorkspaceError("absolute paths are not allowed in worker tools; use a path relative to the workspace")
        target = (self.root / p).resolve(strict=False)
        try:
            rel = target.relative_to(self.root)
        except ValueError as exc:
            raise WorkspaceError("path escapes the workspace") from exc
        if not allow_root and not rel.parts:
            raise WorkspaceError("the workspace root itself is not a file target")
        if target == self.root and not allow_root:
            raise WorkspaceError("the workspace root itself is not a file target")
        self._check_excluded(rel)
        if for_write and target == self.root:
            raise WorkspaceError("cannot write to the workspace root directory")
        return target

    def _check_excluded(self, rel: Path) -> None:
        parts = rel.parts
        for part in parts:
            low = part.lower()
            if low in EXCLUDED_DIRS:
                raise WorkspaceError(f"'{part}' is a protected/ignored folder")
            if low in SENSITIVE_PARTS:
                raise WorkspaceError(f"'{part}' may contain credentials and is blocked")
        if not parts:
            return
        name = parts[-1].lower()
        if name in SENSITIVE_NAMES or Path(name).suffix in SENSITIVE_SUFFIXES:
            raise WorkspaceError("that file may contain credentials and is blocked")
        if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
            raise WorkspaceError("environment/credential files are blocked (use .env.example for a template)")

    def rel(self, path: Path) -> str:
        return path.resolve().relative_to(self.root).as_posix()

    def visible_name(self, name: str) -> bool:
        low = name.lower()
        if low in EXCLUDED_DIRS or low in SENSITIVE_PARTS:
            return False
        if low in SENSITIVE_NAMES or Path(low).suffix in SENSITIVE_SUFFIXES:
            return False
        if low == ".env" or (low.startswith(".env.") and low != ".env.example"):
            return False
        return True


class CheckpointStore:
    """Simple source-tree snapshots kept under .mox/checkpoints in the project."""

    MAX_FILES = 2500
    MAX_FILE_BYTES = 5 * 1024 * 1024
    MAX_TOTAL_BYTES = 100 * 1024 * 1024
    SKIP_DIRS = EXCLUDED_DIRS | {".mox"}

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.root = workspace.root
        self.base = self.root / ".mox" / "checkpoints"

    def create(self, task_id: str, label: str) -> dict:
        seq = int(time.time() * 1000)
        dest = self.base / task_id / f"{seq:013d}"
        dest.mkdir(parents=True, exist_ok=True)
        files: list[dict] = []
        total = 0
        skipped: list[str] = []
        truncated = False
        for current, dirs, names in os.walk(self.root):
            current_p = Path(current)
            dirs[:] = [d for d in dirs if d.lower() not in self.SKIP_DIRS and not (current_p / d).is_symlink()]
            for name in sorted(names):
                source = current_p / name
                if source.is_symlink() or not source.is_file():
                    continue
                if not self.workspace.visible_name(name):
                    continue
                rel = source.relative_to(self.root).as_posix()
                try:
                    size = source.stat().st_size
                    if size > self.MAX_FILE_BYTES:
                        skipped.append(rel)
                        continue
                    if len(files) >= self.MAX_FILES or total + size > self.MAX_TOTAL_BYTES:
                        skipped.append(rel)
                        truncated = True
                        continue
                    dest_file = dest / rel
                    dest_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, dest_file)
                    digest = hashlib.sha256(dest_file.read_bytes()).hexdigest()
                    files.append({"path": rel, "size": size, "sha256": digest})
                    total += size
                except OSError as exc:
                    skipped.append(f"{rel} ({type(exc).__name__})")
        manifest = {
            "id": dest.relative_to(self.root / ".mox" / "checkpoints").as_posix(),
            "task_id": task_id,
            "label": label,
            "created_at": time.time(),
            "files": files,
            "bytes": total,
            "skipped": skipped[:50],
            "truncated": truncated,
        }
        (dest / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return {
            "id": manifest["id"],
            "path": dest.relative_to(self.root).as_posix(),
            "files": len(files),
            "bytes": total,
            "skipped": len(skipped),
            "truncated": truncated,
            "label": label,
            "created_at": manifest["created_at"],
        }


@dataclass(frozen=True)
class CommandDecision:
    decision: str  # allow | approval | deny
    reason: str


# Commands that are always refused, even if the model or a human asks nicely.
_ALWAYS_DENY = [
    r"\b(format-volume|clear-disk|initialize-disk|new-partition|remove-partition|resize-partition|diskpart|mkfs(?:\.\w+)?|fdisk|parted)\b",
    r"\b(bcdedit|bootrec|bootsect|vssadmin|wbadmin|takeown|icacls)\b",
    r"\breg(?:\.exe)?\s+(?:add|delete|import|load|unload)\b",
    r"\bregedit(?:\.exe)?\b",
    r"\b(shutdown(?:\.exe)?|restart-computer|stop-computer|logoff)\b",
    r"\b(set-executionpolicy|set-mppreference|add-mppreference|disable-netfirewallrule|disable-mppreference|disable-windowsdefender)\b",
    r"\bnetsh(?:\.exe)?\b.*\b(firewall|advfirewall)\b",
    r"\bsc(?:\.exe)?\s+(?:delete|stop|config)\b",
    r"\b(schtasks|register-scheduledtask|wmic|runas)(?:\.exe)?\b",
    r"\bnet\s+(?:user|localgroup|share|stop)\b",
    r"\b(invoke-expression|iex|downloadstring)\b",
    r"\b(curl|wget|invoke-webrequest|iwr)\b.*\|\s*(sh|bash|zsh|iex|powershell|pwsh|cmd)\b",
    r"\b(?:add-type|reflection\.assembly)\b.*\b(?:kernel32|advapi32|ntdll|loadlibrary)\b",
]
_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s\"'`<>|;,]*")
_UNC_RE = re.compile(r"\\\\[A-Za-z0-9_.-]+\\[^\s\"'`<>|;,]*")
_SAFE_SHELL = re.compile(r"[;&|`<>\r\n$]")
_SAFE_COMMANDS = [
    re.compile(r"^git\s+status(?:\s+(?:-s|-sb|-s\s+-b|--short|--porcelain|--branch))*$", re.I),
    re.compile(r"^git\s+diff(?:\s+(?:--stat|--name-only|--name-status|--numstat|--shortstat|--no-color|--color=never|--check))*$", re.I),
    re.compile(r"^git\s+log(?:\s+(?:--oneline|--decorate|--stat|--name-only|--name-status|--no-color|--color=never|-n\s+\d+|--max-count=\d+))*$", re.I),
    re.compile(r"^git\s+show(?:\s+(?:--stat|--name-only|--no-patch|--no-color|--format=\w+))*$", re.I),
    re.compile(r"^git\s+branch(?:\s+(?:--show-current|--list|-a|-v|-vv))*$", re.I),
    re.compile(r"^git\s+rev-parse\s+--show-toplevel$", re.I),
    re.compile(r"^git\s+diff\s+--check$", re.I),
    # Tests, typechecks and syntax checks are the worker's autonomous lane.
    re.compile(r"^(?:\.venv[\\/]Scripts[\\/])?python(?:\.exe)?\s+-m\s+pytest(?:\s+[^\s]+)*$", re.I),
    re.compile(r"^pytest(?:\s+[^\s]+)*$", re.I),
    re.compile(r"^(?:pnpm|npm)\s+(?:test(?::[A-Za-z0-9_-]+)?|run\s+(?:test(?::[A-Za-z0-9_-]+)?|build))(?:\s+--\s+[^\s]+)*$", re.I),
    re.compile(r"^pnpm\s+exec\s+(?:tsc\s+--noEmit|vitest\s+run|eslint)(?:\s+[^\s]+)*$", re.I),
    re.compile(r"^node\s+--check\s+[^\s]+$", re.I),
    re.compile(r"^(?:\.venv[\\/]Scripts[\\/])?python(?:\.exe)?\s+--version$", re.I),
]


def assess_command(command: str, workspace_root: str | os.PathLike[str]) -> CommandDecision:
    """Classify a shell command as autonomous, approval-gated, or forbidden."""
    raw = str(command or "").strip()
    if not raw:
        return CommandDecision("deny", "empty command")
    if len(raw) > 5000:
        return CommandDecision("approval", "command is very long; human review required")
    if "\x00" in raw:
        return CommandDecision("deny", "null byte in command")
    if "\n" in raw or "\r" in raw:
        return CommandDecision("approval", "multi-line command needs review")
    lower = raw.lower()
    for pattern in _ALWAYS_DENY:
        if re.search(pattern, lower, flags=re.I):
            return CommandDecision("deny", "command matches a system-destructive pattern")

    root = Path(workspace_root).resolve()
    for match in list(_PATH_RE.finditer(raw)) + list(_UNC_RE.finditer(raw)):
        candidate = match.group(0)
        try:
            path = Path(candidate).resolve(strict=False)
            path.relative_to(root)
        except (ValueError, OSError):
            return CommandDecision("deny", f"command references a path outside the workspace ({candidate[:80]})")

    # Simple read-only/dev commands with no shell composition can run unattended.
    if not _SAFE_SHELL.search(raw) and any(rx.match(raw) for rx in _SAFE_COMMANDS):
        return CommandDecision("allow", "read-only or routine dev command")
    chain = _assess_safe_directory_chain(raw, root)
    if chain == "allow":
        return CommandDecision("allow", "routine dev command after a directory change inside the workspace")
    if chain == "deny":
        return CommandDecision("deny", "command changes to a directory outside the workspace")

    # Remove-Item/rm-style commands are never auto-run; they go to the human.
    if re.search(r"\b(remove-item|rm|rmdir|rd|del|erase|shred|git\s+(?:clean|reset\s+--hard|checkout\s+--))\b", lower):
        return CommandDecision("approval", "may delete or discard files; needs approval")
    if re.search(r"\b(install|uninstall|update|upgrade|push|publish|deploy)\b", lower):
        return CommandDecision("approval", "changes dependencies, remotes or deployment; needs approval")
    return CommandDecision("approval", "not in the autonomous allow-list; needs approval")


def _assess_safe_directory_chain(raw: str, root: Path) -> str | None:
    """Allow `cd <workspace dir> && <routine test>` and `;` variants.

    Only directory changes plus commands from the routine allow-list are
    accepted. Pipes, redirection, variables, subshells and single '&' fail the
    shape check and fall back to the approval queue.
    """
    if "&&" not in raw and ";" not in raw:
        return None
    if re.search(r"[|`<>\r\n$]", raw):
        return None
    segments = [s.strip() for s in re.split(r"\s*(?:&&|;)\s*", raw) if s.strip()]
    if len(segments) < 2:
        return None
    current = root
    moved = False
    for i, segment in enumerate(segments):
        low = segment.lower()
        if re.match(r"^(?:cd|set-location|sl)\b", low):
            match = re.match(r"^(?:cd|set-location|sl)\s+(.+)$", segment, flags=re.I)
            if not match:
                return None
            target = match.group(1).strip()
            if len(target) >= 2 and target[0] == target[-1] and target[0] in "\"'":
                target = target[1:-1]
            if not target or re.search(r"[`$(){}\[\]|&;<>*?]", target):
                return None
            candidate = (current / target).resolve(strict=False)
            try:
                candidate.relative_to(root)
            except ValueError:
                return "deny"
            if not candidate.is_dir():
                return None
            current = candidate
            moved = True
            if i == len(segments) - 1:
                return None
            continue
        if not any(rx.match(segment) for rx in _SAFE_COMMANDS):
            return None
    return "allow" if moved else None
