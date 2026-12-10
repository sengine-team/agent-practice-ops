"""PreToolUse isolation guardrails for oversee, <short>:ovr, subagents, and ao workers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

from agent_ops import isolation_sprawl, release_auth, release_mode

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_PROJECTS_ROOT = Path("/mnt/work/projects")
_READ_ONLY_DISPATCH = frozenset({"research", "review", "investigate"})
_SAFE_DIVISION_FILE_RE = re.compile(
    r"^(?:README\.md|AGENTS\.md|CLAUDE\.md|justfile|pyproject\.toml"
    r"|Cargo\.toml|package\.json|mise\.toml|agent-practice-.*)$"
)
_ALLOWED_WRITE_RE = {
    True: re.compile(r"/prompts/handoff-oversee\.md$"),
    False: re.compile(r"/docs/plans/"),
}
_SHELL_QUOTED_RE = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"|\\.", re.DOTALL)
_MUTATING_SHELL_RE = re.compile(
    r"(?:^|[;&|\n])\s*(?:git\s+(?:commit|push|add|checkout|switch|reset|clean)\b"
    r"|rm\s+|mv\s+|cp\s+|sed\s+-i\b|tee\s+)"
    r"|(?<![0-9&])>>?\s*(?!/dev/null\b)"
)
_CODE_SEARCH_RE = re.compile(r"(?:^|[;&|\n])\s*(?:rg|grep|fd|find|cat|head|tail)\b")

_ROLE_LABELS = {
    True: "General Staff (`oversee`)",
    False: "Division leader (`*:ovr`)",
}
_READ_MSGS = {
    True: (
        "General Staff (`oversee`) cannot read repo files directly. Check "
        "`knowledge-remember search` or `garden/latest.md`, dispatch a read-only "
        '`investigate` worker into `<short>:ao` (`agent-ops dispatch <repo> "..." --mode investigate`), '
        "or hand off to `<short>:ovr`."
    ),
    False: (
        "Division leader (`*:ovr`) cannot deep-read source code directly. Check `docs/` or "
        "`knowledge-remember search`, or dispatch a read-only worker into `<short>:ao` via "
        '`agent-ops dispatch <repo> "..." --mode investigate`.'
    ),
}
_GENERAL_SEARCH_MSG = (
    "General Staff (`oversee`) cannot search repo code directly. Dispatch a read-only "
    "`investigate` worker into `<short>:ao` or hand off to `<short>:ovr`."
)
_EMPTY_INPUT: Mapping[str, object] = MappingProxyType({})


@dataclass(frozen=True)
class PreToolCall:
    """Normalized PreToolUse call fields checked by isolation guardrails."""

    cwd: str
    is_shell: bool = False
    command: str = ""
    subagent: bool = False
    writes: Sequence[str] = ()
    tool_input: Mapping[str, object] = _EMPTY_INPUT
    leader_handoff_write: bool = False


def _is_mutating_shell(command: str) -> bool:
    return bool(_MUTATING_SHELL_RE.search(_SHELL_QUOTED_RE.sub('""', command)))


def _extract_read_path(tool_input: Mapping[str, object], cwd: str) -> Path | None:
    for key in ("file_path", "path", "Path", "target_file"):
        raw = tool_input.get(key)
        if isinstance(raw, str) and raw.strip():
            return (Path(cwd) / raw.strip()).resolve()
    return None


def _allowed_route_read(target: Path, is_general: bool) -> bool:
    if not target.is_relative_to(_PROJECTS_ROOT):
        return True
    if is_general:
        return False
    sub = target.relative_to(_PROJECTS_ROOT).parts[1:]
    if not sub or sub[0] in ("docs", ".agents"):
        return True
    return len(sub) == 1 and bool(_SAFE_DIVISION_FILE_RE.match(sub[0]))


def _read_only_reason(actor: str, call: PreToolCall) -> str:
    if call.writes:
        return f"{actor} may not write files."
    if call.is_shell and _is_mutating_shell(call.command):
        return f"{actor} may not run mutating shell commands."
    return ""


def _check_dispatched(environ: Mapping[str, str], call: PreToolCall) -> str:
    mode = (environ.get("AGENT_OPS_MODE") or environ.get("AGENT_RUNS_MODE", "")).strip()
    if mode in _READ_ONLY_DISPATCH:
        return _read_only_reason(f"Dispatched `{mode}` worker is read-only and", call)
    repo_root = release_auth.resolve_repo_root(environ, call.cwd)
    sidecar = environ.get("AGENT_OPS_SIDECAR", "").strip()
    allowed = (repo_root, Path(sidecar).resolve()) if sidecar else (repo_root,)
    for raw in call.writes:
        target = (Path(call.cwd) / raw).resolve()
        if target.is_relative_to(_PROJECTS_ROOT) and not any(
            target.is_relative_to(root) for root in allowed
        ):
            return (
                f"Dispatched worker for `{repo_root.name}` may not write outside its assigned repo "
                f"(`{target}`)."
            )
    return ""


def _route_shell_reason(is_general: bool, command: str) -> str:
    if _is_mutating_shell(command):
        return f"{_ROLE_LABELS[is_general]} may not run mutating git/file shell commands; dispatch a worker."
    if (
        is_general
        and _CODE_SEARCH_RE.search(command)
        and "/mnt/work/projects/" in command
    ):
        return _GENERAL_SEARCH_MSG
    return ""


def _check_route(environ: Mapping[str, str], call: PreToolCall) -> str:
    if call.is_shell and isolation_sprawl.updates_main_sprawl(
        release_mode.split_segments(call.command) or [], Path(call.cwd)
    ):
        return "Use `agent-practice-sprawl check --no-update` in the main checkout."
    if call.subagent:
        return _read_only_reason("Read-only overseer subagent", call)
    is_general = not (
        environ.get("AGENT_OPS_DIVISION") or environ.get("AGENT_RUNS_DIVISION", "")
    )
    allowed_write = _ALLOWED_WRITE_RE[is_general]
    for raw in call.writes:
        target = (Path(call.cwd) / raw).resolve()
        if not allowed_write.search(target.as_posix()):
            return (
                f"{_ROLE_LABELS[is_general]} may not write product code (`{target}`); "
                "route or dispatch a worker."
            )
    if call.is_shell:
        return _route_shell_reason(is_general, call.command)
    target = _extract_read_path(call.tool_input, call.cwd)
    if target is None or call.writes or _allowed_route_read(target, is_general):
        return ""
    return _READ_MSGS[is_general]


def is_leader(environ: Mapping[str, str]) -> bool:
    """Whether the session was launched as a leader."""
    return environ.get("AGENT_RUNS_MODE") == "route" and not environ.get(
        "AGENT_OPS_DISPATCH_ID"
    )


def pre_tool_reason(environ: Mapping[str, str], call: PreToolCall) -> str:
    """Return a PreToolUse deny reason for automated roles, or empty for interactive sessions."""
    is_dispatched = bool(environ.get("AGENT_OPS_DISPATCH_ID"))
    if not (is_dispatched or is_leader(environ)):
        return ""
    if call.is_shell:
        reason = release_mode.shell_reason(
            environ, call.command, call.cwd, dispatched=is_dispatched
        )
        if reason:
            return reason
    if is_dispatched:
        return _check_dispatched(environ, call)
    return "" if call.leader_handoff_write else _check_route(environ, call)
