"""PreToolUse isolation guardrails for oversee, ovr:<short>, subagents, and ao workers."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_PROJECTS_ROOT = Path("/mnt/work/projects")
_READ_ONLY_DISPATCH = frozenset({"research", "review", "investigate"})
_SAFE_DIVISION_FILES = frozenset(
    {
        "README.md",
        "AGENTS.md",
        "CLAUDE.md",
        "justfile",
        "pyproject.toml",
        "Cargo.toml",
        "package.json",
        "mise.toml",
    }
)
_RELEASE_RE = re.compile(
    r"(?:^|[;&|\n])\s*(?:"
    r"git\b[^\n;&|]*\bpush\b[^\n;&|]*(?:--force(?:-with-lease)?|-f\b|--tags\b)"
    r"|git\b[^\n;&|]*\btag\b"
    r"|gh\s+release\b"
    r"|(?:npm|pnpm|yarn|cargo|uv)\s+publish\b"
    r"|twine\s+upload\b"
    r"|gem\s+push\b"
    r"|sudo\b"
    r"|pkexec\b"
    r"|rm\s+(?:-[^\n;&|]*r[^\n;&|]*f|-[^\n;&|]*f[^\n;&|]*r)\s+(?:/(?:\s|$|[;&|])|~(?:/|\s|$|[;&|]))"
    r")"
)
_MUTATING_SHELL_RE = re.compile(
    r"(?:^|[;&|\n])\s*(?:git\s+(?:commit|push|add|checkout|switch|reset|clean)\b"
    r"|rm\s+|mv\s+|cp\s+|sed\s+-i\b|tee\s+)"
    r"|(?<![0-9&])>>?\s*(?!/dev/null\b)"
)
_CODE_SEARCH_RE = re.compile(r"(?:^|[;&|\n])\s*(?:rg|grep|fd|find|cat|head|tail)\b")


def _extract_read_path(tool_input: Mapping[str, object], cwd: str) -> Path | None:
    for key in ("file_path", "path", "Path", "target_file"):
        raw = tool_input.get(key)
        if isinstance(raw, str) and raw.strip():
            return (Path(cwd) / raw.strip()).resolve()
    return None


def _is_handoff_write(target: Path, expected_name: str) -> bool:
    return target.parent.name == "prompts" and target.name == expected_name


def _allowed_division_read(target: Path) -> bool:
    if not target.is_relative_to(_PROJECTS_ROOT):
        return True
    parts = target.relative_to(_PROJECTS_ROOT).parts
    if len(parts) < 2:
        return True
    sub = parts[1:]
    if sub[0] in ("docs", ".agents"):
        return True
    return len(sub) == 1 and (
        sub[0] in _SAFE_DIVISION_FILES or sub[0].startswith("agent-practice-")
    )


def _check_dispatched(
    environ: Mapping[str, str],
    cwd: str,
    is_shell: bool,
    command: str,
    writes: Sequence[str],
) -> str:
    mode = (
        environ.get("AGENT_OPS_MODE") or environ.get("AGENT_RUNS_MODE") or ""
    ).strip()
    if mode in _READ_ONLY_DISPATCH:
        if writes:
            return f"Dispatched `{mode}` worker is read-only and may not write files."
        if is_shell and _MUTATING_SHELL_RE.search(command):
            return f"Dispatched `{mode}` worker is read-only and may not run mutating shell commands."
        return ""
    repo_raw = environ.get("AGENT_OPS_REPO", "").strip()
    if repo_raw and "/" in repo_raw:
        repo_root = Path(repo_raw).resolve()
    elif repo_raw and (_PROJECTS_ROOT / repo_raw).is_dir():
        repo_root = (_PROJECTS_ROOT / repo_raw).resolve()
    else:
        repo_root = Path(cwd).resolve()
    sidecar_raw = environ.get("AGENT_OPS_SIDECAR", "").strip()
    sidecar_root = Path(sidecar_raw).resolve() if sidecar_raw else None
    for raw in writes:
        target = (Path(cwd) / raw).resolve()
        if not target.is_relative_to(_PROJECTS_ROOT):
            continue
        if target.is_relative_to(repo_root):
            continue
        if sidecar_root is not None and target.is_relative_to(sidecar_root):
            continue
        return (
            f"Dispatched worker for `{repo_root.name}` may not write outside its assigned repo "
            f"(`{target}`)."
        )
    return ""


def _check_route_parent(
    is_general: bool,
    cwd: str,
    is_shell: bool,
    command: str,
    writes: Sequence[str],
    read_target: Path | None,
) -> str:
    expected_handoff = "handoff-oversee.md" if is_general else ""
    for raw in writes:
        target = (Path(cwd) / raw).resolve()
        if is_general and _is_handoff_write(target, expected_handoff):
            continue
        if not is_general and (
            target.parent.name == "prompts" and target.name.startswith("handoff-ovr-")
        ):
            continue
        if not is_general and "/docs/plans/" in target.as_posix():
            continue
        role_label = (
            "General Staff (`oversee`)" if is_general else "Division leader (`ovr:*`)"
        )
        return f"{role_label} may not write product code (`{target}`); route or dispatch a worker."
    if is_shell and _MUTATING_SHELL_RE.search(command):
        role_label = (
            "General Staff (`oversee`)" if is_general else "Division leader (`ovr:*`)"
        )
        return f"{role_label} may not run mutating git/file shell commands; dispatch a worker."
    if is_general:
        if read_target is not None and read_target.is_relative_to(_PROJECTS_ROOT):
            return (
                "General Staff (`oversee`) cannot read repo files directly. Check "
                "`knowledge-remember search` or `garden/latest.md`, dispatch a read-only "
                '`investigate` worker into `ao` (`agent-ops dispatch <repo> "..." --mode investigate`), '
                "or hand off to `ovr:<short>`."
            )
        if (
            is_shell
            and _CODE_SEARCH_RE.search(command)
            and "/mnt/work/projects/" in command
        ):
            return (
                "General Staff (`oversee`) cannot search repo code directly. Dispatch a read-only "
                "`investigate` worker into `ao` or hand off to `ovr:<short>`."
            )
        return ""
    if read_target is not None and not _allowed_division_read(read_target):
        return (
            "Division leader (`ovr:*`) cannot deep-read source code directly. Check `docs/` or "
            "`knowledge-remember search`, or dispatch a read-only worker into `ao` via "
            '`agent-ops dispatch <repo> "..." --mode investigate`.'
        )
    return ""


def pre_tool_reason(
    environ: Mapping[str, str],
    *,
    cwd: str,
    is_shell: bool,
    command: str,
    subagent: bool,
    writes: Sequence[str],
    tool_input: Mapping[str, object],
) -> str:
    """Return a PreToolUse deny reason for automated roles, or empty for interactive sessions."""
    is_dispatched = bool(environ.get("AGENT_OPS_DISPATCH_ID"))
    is_route = environ.get("AGENT_RUNS_MODE") == "route" and not is_dispatched
    if not is_dispatched and not is_route:
        return ""
    if is_shell and _RELEASE_RE.search(command):
        return "Automated agent sessions may not run sudo, pkexec, force-push, release, or publish commands."
    if is_dispatched:
        return _check_dispatched(environ, cwd, is_shell, command, writes)
    if subagent:
        if writes:
            return "Read-only overseer subagent may not write files."
        if is_shell and _MUTATING_SHELL_RE.search(command):
            return "Read-only overseer subagent may not run mutating shell commands."
        return ""
    is_general = not (
        environ.get("AGENT_OPS_DIVISION") or environ.get("AGENT_RUNS_DIVISION")
    )
    read_target = None if writes or is_shell else _extract_read_path(tool_input, cwd)
    return _check_route_parent(is_general, cwd, is_shell, command, writes, read_target)
