"""Classify only recognized evidence in a native completed turn."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from hashlib import sha256
from typing import TYPE_CHECKING

from agent_ops.garden_loop_health_io import parse_object

if TYPE_CHECKING:
    from collections.abc import Mapping

_WAKE_MARK = "Agent Ops ready-work check ["
_IDLE = frozenset(
    {
        "no actionable work",
        "no actionable work is ready",
        "nothing is ready",
        "no ready work",
        "nothing to dispatch",
        "no work is ready",
    }
)
_CHECK = re.compile(
    r"^(?:just (?:ci|test|lint|typecheck)|(?:uv run(?: --locked)? )?(?:pytest|ruff check|basedpyright)|cargo (?:test|check|clippy))(?:\s|$)"
)
_READ = re.compile(
    r"^agent-ops (?:brief list|handoff list|status|dispatch-queue list|decision list)(?:\s|$)"
)
_UNSAFE_SHELL = re.compile(r"[;&|<>\x60$\n\\]")
_EXIT = re.compile(r"^Process exited with code (\d+)\b", re.MULTILINE)


@dataclass
class _Attempt:
    command: str
    cwd: str
    exit_code: int | None = None

    def check_key(self) -> str:
        if _UNSAFE_SHELL.search(self.command) or not _CHECK.match(self.command):
            return ""
        return sha256(f"{self.cwd}\0{self.command}".encode()).hexdigest()[:16]


def _attempt(row: Mapping[str, object]) -> _Attempt:
    raw = row.get("arguments")
    args = parse_object(raw) if isinstance(raw, str) else None
    if row.get("name") != "exec_command" or args is None:
        return _Attempt("", "")
    cmd, cwd = args.get("cmd"), args.get("workdir", "")
    return _Attempt(
        cmd.strip() if isinstance(cmd, str) else "", cwd if isinstance(cwd, str) else ""
    )


@dataclass
class Interval:
    id: str
    wake: bool = False
    calls: dict[str, _Attempt] = field(default_factory=dict)

    def update(self, row: Mapping[str, object]) -> None:
        kind, ident = row.get("type"), row.get("call_id")
        if kind == "user_message" and isinstance(text := row.get("message"), str):
            self.wake |= text.startswith(_WAKE_MARK)
        if kind in (
            "function_call",
            "custom_tool_call",
            "web_search_call",
            "mcp_tool_call",
            "local_shell_call",
        ):
            key = (
                ident
                if isinstance(ident, str) and ident
                else f"unknown:{len(self.calls)}"
            )
            self.calls.setdefault(key, _attempt(row))
        if (
            kind == "function_call_output"
            and isinstance(ident, str)
            and ident in self.calls
        ):
            output = row.get("output")
            if isinstance(output, str) and (match := _EXIT.search(output[:2048])):
                self.calls[ident].exit_code = int(match.group(1))

    def outcome(self, role: str, final: object) -> tuple[str, str]:
        if role == "desk":
            read_only = all(
                _READ.match(call.command) and not _UNSAFE_SHELL.search(call.command)
                for call in self.calls.values()
            )
            idle = (
                isinstance(final, str) and final.strip().rstrip(".").casefold() in _IDLE
            )
            return (
                ("no-op", "") if self.wake and read_only and idle else ("unknown", "")
            )
        if len(self.calls) != 1:
            return "unknown", ""
        call = next(iter(self.calls.values()))
        check = call.check_key()
        if not check or call.exit_code is None:
            return "unknown", ""
        return ("check-failed", check) if call.exit_code else ("evidence", check)
