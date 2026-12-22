"""Require a sign that a Claude or Codex session has someone at its terminal."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from collections.abc import Mapping

PROC_ROOT = Path("/proc")

_CLAUDE_INTERACTIVE = frozenset({"cli", "claude-desktop", "claude-vscode"})
_THREAD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_MAX_ANCESTORS = 32


def claude_refusal(environ: Mapping[str, str]) -> str:
    if not environ.get("CLAUDE_CODE_SESSION_ID", "").strip():
        return ""
    entry = environ.get("CLAUDE_CODE_ENTRYPOINT", "").strip()
    attended = environ.get("CLAUDE_CODE_SESSION_ATTENDED", "").strip() != "0"
    if entry in _CLAUDE_INTERACTIVE and attended:
        return ""
    return "the Claude session is not shown to be interactive"


def _under_unattended_codex() -> bool:
    """Whether ``codex exec`` or the shared Codex daemon is an ancestor.

    A shell under ``codex app-server`` has the daemon's environment, so its pane
    is not the pane of the session that ran the command.
    """
    pid = os.getppid()
    for _ in range(_MAX_ANCESTORS):
        if pid <= 1:
            break
        try:
            raw = (PROC_ROOT / str(pid) / "cmdline").read_bytes()
            stat = (PROC_ROOT / str(pid) / "stat").read_bytes()
            parent = int(stat.rpartition(b")")[2].split()[1])
        except (OSError, ValueError, IndexError):
            break
        argv = raw.decode(errors="replace").split("\0")
        if Path(argv[0]).name == "codex" and {"exec", "e", "app-server"} & set(
            argv[1:]
        ):
            return True
        pid = parent
    return False


def _codex_meta(thread: str, environ: Mapping[str, str]) -> JsonObject | None:
    """The metadata line that opens a Codex thread's session file."""
    home = Path(environ.get("CODEX_HOME", "").strip() or Path.home() / ".codex")
    found = sorted(home.glob(f"sessions/*/*/*/rollout-*-{thread}.jsonl"))
    if not found:
        return None
    try:
        with found[-1].open(encoding="utf-8") as stream:
            line = loads_object(stream.readline())
    except (OSError, UnicodeError):
        return None
    payload = None if line is None else line.get("payload")
    return payload if isinstance(payload, JsonObject) else None


def codex_refusal(environ: Mapping[str, str]) -> str:
    thread = environ.get("CODEX_THREAD_ID", "").strip()
    if not thread:
        return ""
    refused = "the Codex session is not shown to be interactive"
    if _THREAD_ID.fullmatch(thread) is None or _under_unattended_codex():
        return refused
    meta = _codex_meta(thread, environ)
    if meta is None:
        return refused
    started = meta.get("originator"), meta.get("source")
    return "" if started == ("codex-tui", "cli") else refused
