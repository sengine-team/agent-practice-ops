"""Prevent routing sessions from updating Sprawl baselines in main checkouts."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops import release_mode

if TYPE_CHECKING:
    from collections.abc import Sequence

_LAUNCH_PREFIXES = frozenset({"command", "env", "time"})
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _shell_command(segment: Sequence[str]) -> Sequence[str]:
    for index, token in enumerate(segment):
        if Path(token).name not in _LAUNCH_PREFIXES and not _ASSIGNMENT.match(token):
            return segment[index:]
    return ()


def _main_checkout(path: Path) -> bool:
    for parent in (path, *path.parents):
        marker = parent / ".git"
        if marker.exists():
            return marker.is_dir()
    return False


def _sprawl_check_root(args: Sequence[str], cwd: Path) -> Path:
    root = cwd
    for i, arg in enumerate(args):
        if arg == "--root" and i + 1 < len(args):
            root = cwd / Path(args[i + 1]).expanduser()
        elif arg.startswith("--root="):
            root = cwd / Path(arg.removeprefix("--root=")).expanduser()
    return root.resolve()


def updates_main_sprawl(segments: Sequence[Sequence[str]], cwd: Path) -> bool:
    """Recognize direct Sprawl checks, including common cd and --root forms."""
    where = cwd
    for segment in segments:
        command = _shell_command(segment)
        if not command:
            continue
        program, *args = command
        if program == "cd" and len(args) == 1:
            where /= Path(args[0]).expanduser()
        if (
            Path(program).name == "agent-practice-sprawl"
            and args[:1] == ["check"]
            and "--no-update" not in args
            and _main_checkout(_sprawl_check_root(args[1:], where))
        ):
            return True
    return False


def main_sprawl_reason(is_shell: bool, command: str, cwd: str) -> str:
    """Deny reason for a shell command that would update a main checkout's Sprawl baseline."""
    if is_shell and updates_main_sprawl(
        release_mode.split_segments(command) or [], Path(cwd)
    ):
        return "Use `agent-practice-sprawl check --no-update` in the main checkout."
    return ""
