"""Read exact Codex hook errors and foreground identity from Herdr."""

from __future__ import annotations

from hashlib import sha256
from typing import TYPE_CHECKING

from agent_ops.jsontypes import JsonObject, loads_object

if TYPE_CHECKING:
    from agent_ops.commands import Runner

_REASON = "└ plugin contents changed; hook approval required"


def occurrences(screen: str) -> list[str]:
    lines = [line.strip() for line in screen.splitlines() if line.strip()]
    # A relaunched TUI can share the terminal's scrollback with its predecessor.
    start = max(
        (i for i, line in enumerate(lines) if line.startswith(">_ OpenAI Codex (")),
        default=0,
    )
    return [
        sha256("\n".join(lines[max(start, i - 5) : i]).encode()).hexdigest()
        for i in range(start + 1, len(lines))
        if lines[i] == _REASON and lines[i - 1] == "• Hook failed"
    ]


def foreground_group(run: Runner, pane: str) -> object:
    reply = run(["pane", "process-info", "--pane", pane])
    data = loads_object(reply.stdout) if reply.returncode == 0 else None
    result = data.get("result") if data is not None else None
    info = result.get("process_info") if isinstance(result, JsonObject) else None
    return (
        info.get("foreground_process_group_id")
        if isinstance(info, JsonObject)
        else None
    )
